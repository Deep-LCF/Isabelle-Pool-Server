"""Document load with `from_disk`: the document is a file on the server's disk with the files it
imports (session_files.py)."""
from pydantic import Field

from .API_models import DocumentLoadRequest


class DocumentFileLoadRequest(DocumentLoadRequest):
    from_disk: bool = Field(
        default=False,
        description="With report and master_dir: the document is the file "
                    "<master_dir>/<theory>.thy on the server's disk together with every "
                    "theory it imports from source; later loads check only what changed in "
                    "any of them, and the report covers the imported files (`imports`).",
    )
