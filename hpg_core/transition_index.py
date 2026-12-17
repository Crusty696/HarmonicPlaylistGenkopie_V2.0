"""Gemeinsame Zuordnung von Übergangsempfehlungen für Anzeige und Export."""


def recommendations_by_index(recommendations) -> dict:
    """Nur ohne Paarindex gilt die Listenposition. Explizite Paare haben Vorrang."""
    by_index = {}
    explicit = set()
    missing = object()
    for position, rec in enumerate(recommendations or ()):
        index = getattr(rec, "index", missing)
        if index is missing:
            by_index.setdefault(position, rec)
            continue
        # Ältere Daten können den Paarindex als Dezimaltext enthalten.
        if isinstance(index, str) and index.isdecimal():
            try:
                index = int(index)
            except ValueError:
                continue
        if type(index) is not int or index < 0:
            continue
        # Widersprüchliche explizite Angaben dürfen gesperrte Cues nicht
        # nachträglich für Vorschau oder Export freigeben.
        if index in explicit and getattr(by_index[index], "plan", None) is None:
            continue
        by_index[index] = rec
        explicit.add(index)
    return by_index
