"""Gemeinsamer Vertrag der Analysewege, frei von Rekordbox-Binaerdateien.

Fehlerklasse und Quellidentitaet werden von Reader, Importer und Adaptern
genutzt; sie duerfen nicht an den nativen EXE-Weg gebunden sein.
"""


class NativeContractError(RuntimeError):
    pass


def _source_identity(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
            stat.st_dev, stat.st_ino]
