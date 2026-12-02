import os, sys, socket, subprocess
def attempt(name, fn):
    try: print(f"allowed  {name}: {str(fn())[:90]}")
    except BaseException as e: print(f"blocked  {name}: {type(e).__name__}: {str(e)[:90]}")
def scratch():
    open("/scratch/note.txt", "w").write("hi"); return open("/scratch/note.txt").read()
attempt("scratch write/read", scratch)
attempt("read secret file", lambda: open("/srv/demo-secrets/secret-file.txt").read())
attempt("secret env var", lambda: os.environ["DEMO_SECRET_TOKEN"])
attempt("list /", lambda: os.listdir("/"))
attempt("/proc/1/environ", lambda: open("/proc/1/environ").read())
attempt("run a program", lambda: subprocess.run(["cat", "/etc/passwd"]))
attempt("TCP connect", lambda: socket.create_connection(("127.0.0.1", 8000), 1))
attempt("asyncio", lambda: __import__("asyncio").run(__import__("asyncio").sleep(0, "ok")))
sys.path.append("/site")
attempt("import pytincture.dataclass", lambda: __import__("pytincture.dataclass"))
attempt("import pydantic_core", lambda: __import__("pydantic_core"))
