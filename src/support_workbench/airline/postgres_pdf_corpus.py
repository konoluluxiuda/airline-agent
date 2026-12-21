"""Install and open a private snapshot of the registered consultation corpus."""

from . import pdf_consultation as pdf
from .bootstrap import SetupError, _private_write


CORPUS_DIRECTORY = "pdf-consultation"


def copy_corpus(source, destination):
    """Copy registered versions and verify the actual copied bytes before use."""
    try:
        source = pdf._directory(source)
        catalog_bytes = pdf._read(source / "catalog.json", pdf._MANIFEST_LIMIT)
        destination.mkdir(mode=0o700)
        _private_write(destination / "catalog.json", catalog_bytes)
        catalog = pdf._load_catalog(destination)
        for source_id, versions in catalog["versions"].items():
            target_source = destination / source_id
            target_source.mkdir(mode=0o700)
            for version, digest in versions.items():
                folder = pdf._directory(source / source_id / version)
                copied = target_source / version
                copied.mkdir(mode=0o700)
                for name, limit in (("manifest.json", pdf._MANIFEST_LIMIT), ("original.pdf", pdf._PDF_LIMIT),
                                    ("middle.json", pdf._RESULT_LIMIT)):
                    _private_write(copied / name, pdf._read(folder / name, limit))
                pdf._load_document(destination, source_id, version, digest)
        checksum = pdf._sha(catalog_bytes)
        open_corpus(destination, checksum)
        return checksum
    except (OSError, pdf.PdfConsultationError):
        raise SetupError("postgres_pdf_corpus_unavailable") from None


def open_corpus(directory, checksum):
    try:
        catalog = directory / "catalog.json"
        if pdf._sha(pdf._read(catalog, pdf._MANIFEST_LIMIT)) != checksum:
            raise SetupError("postgres_pdf_catalog_changed")
        library = pdf.PdfConsultationLibrary(directory)
        if pdf._sha(pdf._read(catalog, pdf._MANIFEST_LIMIT)) != checksum:
            raise SetupError("postgres_pdf_catalog_changed")
        return library
    except (OSError, pdf.PdfConsultationError):
        raise SetupError("postgres_pdf_corpus_unavailable") from None
