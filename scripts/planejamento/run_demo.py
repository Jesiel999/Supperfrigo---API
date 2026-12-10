"""Start the integrated CORUJA API for the isolated test database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import uvicorn
from app import app
port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8010
uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
