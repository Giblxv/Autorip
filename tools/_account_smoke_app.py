"""AutoRIP real numa pasta temporária, para o smoke de contas (tools/smoke_account_ui.cjs)."""
import json
import os
from pathlib import Path
import sys
import tempfile
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autorip import server


def main():
    with tempfile.TemporaryDirectory(prefix="autorip-account-browser-") as folder:
        home = os.environ.get("AUTORIP_SMOKE_HOME") or folder
        os.environ["AUTORIP_HOME"] = home
        config = Path(home, "autorip.json")
        if not config.exists():
            config.write_text(json.dumps(dict(auto_mode=False, auto_update=False, offline_mode=True)), encoding="utf-8")
        server.APP = server.App()
        with ThreadingHTTPServer(("127.0.0.1", 0), server.H) as http:
            print(json.dumps(dict(url=f"http://127.0.0.1:{http.server_port}")), flush=True)
            http.serve_forever()


if __name__ == "__main__":
    main()
