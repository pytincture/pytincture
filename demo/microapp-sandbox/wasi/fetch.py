"""Download pinned Wasmtime and CPython-for-WASI builds (x86_64 Linux)."""
import io, tarfile, urllib.request, zipfile, pathlib, sys
dest = pathlib.Path(sys.argv[1]); dest.mkdir(parents=True, exist_ok=True)
w = urllib.request.urlopen("https://github.com/bytecodealliance/wasmtime/releases/download/v51.0.0/wasmtime-v51.0.0-x86_64-linux.tar.xz").read()
with tarfile.open(fileobj=io.BytesIO(w), mode="r:xz") as t:
    m = next(x for x in t.getmembers() if x.name.endswith("/wasmtime"))
    (dest / "wasmtime").write_bytes(t.extractfile(m).read()); (dest / "wasmtime").chmod(0o755)
p = urllib.request.urlopen("https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.13.17/python-3.13.17-wasi_sdk-24.zip").read()
zipfile.ZipFile(io.BytesIO(p)).extractall(dest / "python")
print(f"downloaded to {dest}")
