"""One fix to Apache Ossie's NVIDIA converter (Apache-2.0), applied while the engine image is built.

The engine can describe one table as two business concepts. The converter then cannot tell which of the two
datasets a join belongs to and refuses the whole export. This picks the dataset holding most of the join's
columns instead. The build fails if the converter's code no longer matches, so the patch is never silently lost."""
from pathlib import Path

from ossie_nvidia_auto_ontology import native_converter

OLD = """    if len(matching) == 1:
        return matching[0]
    raise AutoOntologyConversionError(
        f"Cannot map relationship on table"""
NEW = """    if len(matching) == 1:
        return matching[0]
    if candidates:
        return max(matching or candidates, key=lambda name: len(set(columns) & term_columns.get(name, set())))
    raise AutoOntologyConversionError(
        f"Cannot map relationship on table"""

path = Path(native_converter.__file__)
source = path.read_text(encoding="utf-8")
if source.count(OLD) != 1:
    raise SystemExit("The Ossie converter changed. Check engine/patch_converter.py against the new version.")
path.write_text(source.replace(OLD, NEW), encoding="utf-8")
