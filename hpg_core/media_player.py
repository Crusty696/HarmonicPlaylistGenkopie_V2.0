"""QMediaPlayer stoppen, ohne die Python-GIL zu halten.

Ein direkter ``player.stop()`` aus Python haelt die GIL, waehrend Qt die
Zustandssignale an Python-Slots ausliefert und dabei Qts interne
Signal/Slot-Mutexe sperrt. Gleichzeitig loescht ein Thread des
FFmpeg-Backends eigene Objekte; deren ``~QObject`` haelt einen solchen Mutex
und ruft eine sip-Methode des aus Python erzeugten Players oder
Audioausgangs, die die GIL braucht. Ergebnis: Deadlock (GIL gegen Mutex).
``QMetaObject.invokeMethod`` gibt die GIL fuer die Dauer des Aufrufs frei
(Py_BEGIN_ALLOW_THREADS in PyQt6/bindings/QtCore/qobjectdefs.sip) und laeuft
mit DirectConnection trotzdem synchron. Scheitert ein Aufruf, wirft PyQt
RuntimeError.

Beide Helfer nur im Thread des Players aufrufen (hier: GUI-Thread).
DirectConnection wechselt den Thread nicht.
"""
from PyQt6.QtCore import Q_ARG, QMetaObject, QUrl, Qt


def stop_player(player):
    """Stoppt den Player synchron; die geladene Quelle bleibt erhalten."""
    QMetaObject.invokeMethod(player, "stop", Qt.ConnectionType.DirectConnection)


def release_player_source(player):
    """Stoppt den Player und loest seine Quelle, beides ohne gehaltene GIL."""
    stop_player(player)
    QMetaObject.invokeMethod(
        player, "setSource", Qt.ConnectionType.DirectConnection, Q_ARG(QUrl, QUrl())
    )
