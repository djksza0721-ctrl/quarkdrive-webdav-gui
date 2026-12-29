import sys
import shutil
from pathlib import Path
from importlib.metadata import distributions

target = Path(sys.argv[1])
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", target / "Python.txt")
for dist in distributions():
    name = dist.metadata["Name"]
    for f in dist.files or ():
        if f.name.lower().startswith(("license", "copying", "notice")) and ".dist-info/" in str(f):
            shutil.copyfile(f.locate(), target / f"{name}-{f.name}.txt")
