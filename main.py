import logging
import webbrowser
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from analyzer import (
    scan_directory, analyze_python_file, analyze_frontend_file,
    build_links, compute_dead_files, get_demo_data
)

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Codebase Architecture Mapper",
    description="Tool di Visual Management per la mappatura di file, relazioni FE-BE e file morti."
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/vendor", StaticFiles(directory=str(Path(__file__).parent / "vendor")), name="vendor")


# --- ENDPOINT DI SCANSIONE ---

@app.get("/api/scan")
def scan_project(path: str = Query(..., description="Path assoluto del progetto da scansionare")):
    if path.lower() == "demo":
        # Ritorna dati demo pre-compilati per esplorare l'app all'istante
        return get_demo_data()
        
    target = Path(path)
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=400, detail="Il percorso specificato non esiste o non è una cartella valida.")
        
    files, python_files, frontend_files = scan_directory(target)
    
    # Processa i file Backend
    for p_path, f_info in python_files:
        analyze_python_file(p_path, f_info)
        
    # Processa i file Frontend
    for f_path, f_info in frontend_files:
        analyze_frontend_file(f_path, f_info)
        
    # Link prima, poi dead detection (usa i link come fonte di verità)
    links = build_links(files)
    compute_dead_files(files, links)

    # Hotspot: conta gli archi entranti per file
    incoming_counts: dict = {}
    for link in links:
        incoming_counts[link["target"]] = incoming_counts.get(link["target"], 0) + 1
    for f in files:
        f["incoming_count"] = incoming_counts.get(f["path"], 0)

    return {
        "project_metadata": {
            "root": str(target.absolute()),
            "scan_timestamp": datetime.now().isoformat(),
            "is_demo": False
        },
        "files": files,
        "links": links
    }

@app.get("/api/preview")
def preview_file(root: str, file: str):
    root_path = Path(root).resolve()
    file_path = (root_path / file).resolve()
    try:
        file_path.relative_to(root_path)
    except ValueError:
        raise HTTPException(status_code=403, detail="Accesso non consentito")
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File non trovato")
    try:
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        lines = content.splitlines()
        return {"lines": lines[:60], "total_lines": len(lines), "truncated": len(lines) > 60}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

FRONTEND = Path(__file__).parent / "frontend"


# --- PORTALE WEB INCORPORATO (FRONTEND INTERATTIVO) ---

@app.get("/", response_class=HTMLResponse)
def get_dashboard():
    return HTMLResponse(content=(FRONTEND / "index.html").read_text(encoding="utf-8"))


@app.get("/manual", response_class=HTMLResponse)
def get_manual():
    return HTMLResponse(content=(FRONTEND / "manual.html").read_text(encoding="utf-8"))


# --- RUNNER LOGICO ---

if __name__ == "__main__":
    import uvicorn
    print("Avvio del server di mappatura locale...")
    print("Dashboard disponibile su: http://127.0.0.1:8000")
    webbrowser.open("http://127.0.0.1:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000)
