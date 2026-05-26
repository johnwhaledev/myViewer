import ast
import re
import logging
from pathlib import Path
from datetime import datetime

logger = logging.getLogger(__name__)


def get_annotation(node) -> str:
    """Estrae la stringa del tipo da un nodo AST (es. 'List[str]', 'Optional[int]')."""
    if node is None:
        return ""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{get_annotation(node.value)}.{node.attr}"
    if isinstance(node, ast.Subscript):
        return f"{get_annotation(node.value)}[{get_annotation(node.slice)}]"
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.Tuple):
        return ", ".join(get_annotation(e) for e in node.elts)
    return "Any"


def detect_layer(rel_path: str, file_type: str) -> str:
    """Classifica un file nel suo layer architetturale dal path e dal nome."""
    p = rel_path.lower()
    name = Path(rel_path).stem.lower()

    if file_type in {'.html', '.css', '.js', '.ts'}:
        return 'frontend'
    if name in {'config', 'settings', 'constants', 'configuration', 'env', 'logger'}:
        return 'config'
    if 'router' in name or '/routers/' in p or '/routes/' in p:
        return 'router'
    if '/core/' in p or name in {'database', 'db', 'security', 'auth_db', 'middleware', 'auth'}:
        return 'core'
    if '/internal/' in p:
        return 'internal'
    if '/utils/' in p or name.endswith('_utils') or name.endswith('_helpers') or name == 'utils':
        return 'utils'
    if '/models/' in p or name.startswith('model') or name.endswith('_model'):
        return 'model'
    if name.startswith('test_') or '/tests/' in p or '/_tests/' in p:
        return 'test'
    return 'module'


def read_gitignore_dirs(root_path: Path) -> set:
    """Legge .gitignore e restituisce i pattern semplici di cartella da escludere."""
    gitignore = root_path / '.gitignore'
    extra = set()
    if not gitignore.exists():
        return extra
    for line in gitignore.read_text(encoding='utf-8', errors='ignore').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        clean = line.strip('/')
        if '/' not in clean and '*' not in clean and clean:
            extra.add(clean)
    return extra


def scan_directory(root_path: Path):
    """Scansiona ricorsivamente la cartella escludendo cartelle di sistema e build."""
    exclude_dirs = {
        '.git', '__pycache__', 'node_modules', '.venv', 'venv',
        'env', '.env', '.idea', '.vscode', 'dist', 'build',
        '.pytest_cache', '.mypy_cache', 'site-packages', 'migrations',
        'coverage', '_archive', 'data', 'logs',
        'vendor', 'vendors', 'lib', 'libs', 'third_party'
    }
    exclude_dirs |= read_gitignore_dirs(root_path)

    skip_extensions = {
        '.png', '.jpg', '.jpeg', '.gif', '.ico', '.svg', '.webp',
        '.woff', '.woff2', '.ttf', '.eot', '.otf',
        '.map', '.pyc', '.pyd', '.pyo', '.pkl',
        '.zip', '.tar', '.gz', '.exe', '.dll',
    }

    file_list = []
    python_files = []
    frontend_files = []

    for path in root_path.rglob('*'):
        if any(excluded in path.parts for excluded in exclude_dirs):
            continue
        if not path.is_file():
            continue

        rel_path = path.relative_to(root_path).as_posix()
        suffix = path.suffix.lower()
        if suffix in skip_extensions:
            continue

        file_info = {
            "path": rel_path,
            "name": path.name,
            "type": suffix,
            "size_kb": round(path.stat().st_size / 1024, 2),
            "layer": detect_layer(rel_path, suffix),
            "is_dead": False,
            "incoming_count": 0,
            "imports": [],
            "exports_api": [],
            "internal_functions": [],
            "skeleton": [],
            "api_calls": []
        }

        file_list.append(file_info)
        if suffix == '.py':
            python_files.append((path, file_info))
        elif suffix in {'.js', '.ts', '.html'}:
            frontend_files.append((path, file_info))

    return file_list, python_files, frontend_files


def analyze_python_file(file_path: Path, file_info: dict):
    """Analizza i file Python usando AST per estrarre import, funzioni e rotte API."""
    try:
        tree = ast.parse(file_path.read_text(encoding='utf-8', errors='ignore'))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for name in node.names:
                    file_info["imports"].append(name.name)

            elif isinstance(node, ast.ImportFrom) and node.module:
                file_info["imports"].append(node.module)
                for alias in node.names:
                    if alias.name != '*':
                        file_info["imports"].append(f"{node.module}.{alias.name}")

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                file_info["internal_functions"].append(node.name)
                args_list = []
                for arg in node.args.args:
                    if arg.arg in ('self', 'cls'):
                        continue
                    anno = f": {get_annotation(arg.annotation)}" if arg.annotation else ""
                    args_list.append(f"{arg.arg}{anno}")
                ret = f" -> {get_annotation(node.returns)}" if node.returns else ""
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                file_info["skeleton"].append({
                    "name": node.name,
                    "signature": f"{prefix} {node.name}({', '.join(args_list)}){ret}",
                    "is_async": isinstance(node, ast.AsyncFunctionDef)
                })

                for decorator in node.decorator_list:
                    if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)):
                        continue
                    if decorator.func.attr not in {'get', 'post', 'put', 'delete', 'patch', 'route', 'api_route'}:
                        continue
                    method = decorator.func.attr.upper()
                    route_path = None
                    if decorator.args and isinstance(decorator.args[0], ast.Constant):
                        route_path = decorator.args[0].value
                    else:
                        for kw in decorator.keywords:
                            if kw.arg == 'path' and isinstance(kw.value, ast.Constant):
                                route_path = kw.value.value
                                break
                    if route_path:
                        file_info["exports_api"].append({
                            "method": method if method != 'API_ROUTE' else 'GET',
                            "path": route_path,
                            "handler": node.name
                        })

    except Exception:
        logger.warning("Errore analisi AST: %s", file_path)


def analyze_frontend_file(file_path: Path, file_info: dict):
    """Scansiona file JS/HTML con Regex per trovare chiamate fetch/axios e import."""
    try:
        content = file_path.read_text(encoding='utf-8', errors='ignore')

        # axios.METHOD('/url') — metodo estratto dal nome della funzione
        axios_pattern = r'axios\.(get|post|put|delete|patch)\(\s*[\'"`](/[^\'"`]+)[\'"`]'
        for m in re.finditer(axios_pattern, content, re.IGNORECASE):
            file_info["api_calls"].append({
                "method": m.group(1).upper(),
                "path": m.group(2).split('?')[0]
            })

        # fetch('/url') — metodo cercato nel contesto locale dei 200 char successivi
        fetch_pattern = r'fetch\(\s*[\'"`](/[^\'"`]+)[\'"`]'
        for m in re.finditer(fetch_pattern, content):
            context = content[m.start():m.start() + 200]
            method_match = re.search(
                r'method\s*:\s*[\'"`](GET|POST|PUT|DELETE|PATCH)[\'"`]',
                context, re.IGNORECASE
            )
            file_info["api_calls"].append({
                "method": method_match.group(1).upper() if method_match else "GET",
                "path": m.group(1).split('?')[0]
            })

        # ES6 import/from con percorso relativo ./
        for imp in re.findall(r'(?:import|from)\s+[\'"`]\.\/([^\'"`]+)[\'"`]', content):
            file_info["imports"].append(imp)
        # HTML src= e href= con percorso relativo senza ./
        for imp in re.findall(r'(?:src|href)=[\'"`]([^\'"`:]+\.(?:js|css|html))[\'"`]', content):
            file_info["imports"].append(imp)

    except Exception:
        logger.warning("Errore analisi frontend: %s", file_path)


def compute_dead_files(files: list, links: list):
    """Marca is_dead=True sui file non raggiungibili dal grafo e senza rotte API."""
    non_code = {'.txt', '.md', '.json', '.yaml', '.yml', '.toml', '.cfg', '.ini', '.env', '.gitignore', ''}
    entry_points = {'main', 'app', 'index', 'wsgi', 'asgi', 'runner', 'run', 'server'}

    connected = {link["source"] for link in links} | {link["target"] for link in links}

    for f in files:
        path_obj = Path(f["path"])
        if f["type"] in non_code or path_obj.stem == '__init__':
            continue
        if path_obj.stem in entry_points or f["type"] == '.html':
            continue
        if f["path"] in connected or f["exports_api"]:
            continue
        f["is_dead"] = True


def build_links(files: list) -> list:
    """Genera i link logici (IMPORT e HTTP_CALL) tra i file del progetto."""
    links = []

    # Indice rotte BE: path → file sorgente
    route_to_file: dict[str, str] = {}
    for f in files:
        for api in f["exports_api"]:
            route_to_file[api["path"]] = f["path"]

    # Indice file: stem e path-senza-estensione → file info
    stem_index: dict[str, str] = {}
    path_index: dict[str, str] = {}
    for f in files:
        stem_index[Path(f["path"]).stem] = f["path"]
        path_index[f["path"].rsplit('.', 1)[0]] = f["path"]

    for f in files:
        # Link HTTP: FE → BE
        for call in f["api_calls"]:
            for be_route, be_file in route_to_file.items():
                be_regex = re.sub(r'\{[^}]+\}', '[^/]+', be_route)
                be_regex = re.sub(r':[^/]+', '[^/]+', be_regex)
                if re.match(f"^{be_regex}$", call["path"]):
                    links.append({
                        "source": f["path"],
                        "target": be_file,
                        "type": "HTTP_CALL",
                        "details": f"{call['method']} {call['path']}"
                    })
                    break

        # Link IMPORT: file → modulo
        all_paths = {g["path"] for g in files}
        seen_targets: set[str] = set()
        for imp in f["imports"]:
            imp_as_path = imp.replace('.', '/')
            # Suffix match: "assets/js/ui.js" → "frontend/assets/js/ui.js"
            suffix_match = next(
                (p for p in all_paths if p.endswith('/' + imp) or p == imp), None
            )
            target_path = (
                stem_index.get(imp) or
                path_index.get(imp_as_path) or
                stem_index.get(Path(imp).stem) or
                suffix_match
            )
            if target_path and target_path != f["path"] and target_path not in seen_targets:
                seen_targets.add(target_path)
                links.append({
                    "source": f["path"],
                    "target": target_path,
                    "type": "IMPORT",
                    "details": f"import {imp}"
                })

    return links


def get_demo_data() -> dict:
    """Struttura dati fittizia di un'app MIDI per la modalità demo."""
    return {
        "project_metadata": {
            "root": "/progetti/fastapi-midi-generator",
            "scan_timestamp": datetime.now().isoformat(),
            "is_demo": True
        },
        "files": [
            {
                "path": "main.py", "name": "main.py", "type": ".py", "size_kb": 12.4,
                "layer": "module", "is_dead": False, "incoming_count": 2,
                "imports": ["fastapi", "midi_generator", "auth", "database"],
                "exports_api": [
                    {"method": "POST", "path": "/api/midi/generate", "handler": "generate_midi_endpoint"},
                    {"method": "GET", "path": "/api/midi/presets", "handler": "get_presets_endpoint"}
                ],
                "internal_functions": ["startup_db_client", "generate_midi_endpoint", "get_presets_endpoint"],
                "skeleton": [], "api_calls": []
            },
            {
                "path": "midi_generator.py", "name": "midi_generator.py", "type": ".py", "size_kb": 45.2,
                "layer": "module", "is_dead": False, "incoming_count": 1,
                "imports": ["mido", "random", "database"], "exports_api": [],
                "internal_functions": ["create_track", "add_notes", "save_to_buffer"],
                "skeleton": [], "api_calls": []
            },
            {
                "path": "auth.py", "name": "auth.py", "type": ".py", "size_kb": 8.1,
                "layer": "core", "is_dead": False, "incoming_count": 1,
                "imports": ["jwt", "database"], "exports_api": [],
                "internal_functions": ["verify_token", "create_access_token"],
                "skeleton": [], "api_calls": []
            },
            {
                "path": "database.py", "name": "database.py", "type": ".py", "size_kb": 14.5,
                "layer": "core", "is_dead": False, "incoming_count": 3,
                "imports": ["sqlite3"], "exports_api": [],
                "internal_functions": ["get_db_connection", "save_preset", "load_presets"],
                "skeleton": [], "api_calls": []
            },
            {
                "path": "utils_unused.py", "name": "utils_unused.py", "type": ".py", "size_kb": 3.2,
                "layer": "utils", "is_dead": True, "incoming_count": 0,
                "imports": ["math"], "exports_api": [],
                "internal_functions": ["calculate_midi_tempo", "legacy_note_parser"],
                "skeleton": [], "api_calls": []
            },
            {
                "path": "frontend/index.html", "name": "index.html", "type": ".html", "size_kb": 18.2,
                "layer": "frontend", "is_dead": False, "incoming_count": 0,
                "imports": ["app.js", "styles.css"], "exports_api": [],
                "internal_functions": [], "skeleton": [], "api_calls": []
            },
            {
                "path": "frontend/app.js", "name": "app.js", "type": ".js", "size_kb": 9.3,
                "layer": "frontend", "is_dead": False, "incoming_count": 1,
                "imports": [], "exports_api": [],
                "internal_functions": ["initAlpine", "triggerMidiGeneration"],
                "skeleton": [],
                "api_calls": [
                    {"method": "POST", "path": "/api/midi/generate"},
                    {"method": "GET", "path": "/api/midi/presets"}
                ]
            },
            {
                "path": "frontend/legacy_ui_backup.js", "name": "legacy_ui_backup.js", "type": ".js", "size_kb": 5.4,
                "layer": "frontend", "is_dead": True, "incoming_count": 0,
                "imports": [], "exports_api": [],
                "internal_functions": ["oldRenderKnobs"],
                "skeleton": [], "api_calls": []
            }
        ],
        "links": [
            {"source": "main.py", "target": "midi_generator.py", "type": "IMPORT", "details": "import midi_generator"},
            {"source": "main.py", "target": "auth.py", "type": "IMPORT", "details": "import auth"},
            {"source": "main.py", "target": "database.py", "type": "IMPORT", "details": "import database"},
            {"source": "midi_generator.py", "target": "database.py", "type": "IMPORT", "details": "import database"},
            {"source": "auth.py", "target": "database.py", "type": "IMPORT", "details": "import database"},
            {"source": "frontend/index.html", "target": "frontend/app.js", "type": "IMPORT", "details": "src=app.js"},
            {"source": "frontend/app.js", "target": "main.py", "type": "HTTP_CALL", "details": "POST /api/midi/generate"},
            {"source": "frontend/app.js", "target": "main.py", "type": "HTTP_CALL", "details": "GET /api/midi/presets"}
        ]
    }
