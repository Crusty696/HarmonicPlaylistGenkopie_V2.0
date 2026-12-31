"""Versionsprüfung für die unveränderten Hörtest-Referenzwerte."""

from hpg_core.app_metadata import APP_VERSION


def normalize_manifest_version(projection):
    # Nur die Kopie für den Inhaltsvergleich auf die Referenzversion beziehen.
    # Das tatsächlich erzeugte Manifest muss zur laufenden App passen.
    assert projection["app_version"] == APP_VERSION
    projection["app_version"] = "3.7.2"
