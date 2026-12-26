"""Parameter explanations from the accepted GUI design."""

from ..config import PARALLEL_ADAPTIVE_MAX_WORKERS, PARALLEL_AUTO_MAX_WORKERS

HELP: dict[str, tuple[str, str, str, str]] = {
    "bpm_tolerance": (
        "Wie weit das Tempo zweier Nachbartitel auseinander liegen darf.",
        "±1 ist streng, ±2 lässt mehr zu. Was darüber liegt, wird nicht als Übergang geplant. Halbes und doppeltes Tempo wird erkannt.",
        "Kleiner: ruhigeres Pitchen. Größer: mehr Auswahl.",
        "",
    ),
    "verify_audio": (
        "Jeder Übergang wird zur Probe gerendert; passt er nicht, wird eine Alternative gesucht.",
        "Ab Start eingeschaltet. Ausgeschaltet geht es schneller, die Übergänge sind dann aber nur berechnet.",
        "Damit nur Übergänge in der Playlist stehen, die auch als Audio funktionieren.",
        "",
    ),
    "three_sets": (
        "Erstellt in einem Lauf drei Sets samt Audioprüfung, Playlist-Dateien und Screenshots.",
        "Ein und dann Playlist generieren. Die gewählte Länge gilt dann nicht.",
        "Wenn du alle drei Setlängen auf einmal brauchst.",
        "",
    ),
    "analysis_workers": (
        "Wie viele Titel gleichzeitig analysiert werden.",
        f"Die Automatik startet mit bis zu {PARALLEL_AUTO_MAX_WORKERS} Prozessen. "
        f"Sie kann die Zahl ab 20 Dateien je nach CPU und freiem Arbeitsspeicher "
        f"auf bis zu {PARALLEL_ADAPTIVE_MAX_WORKERS} erhöhen.",
        "Hochstellen bei großen Sammlungen, wenn der PC sonst nichts zu tun hat.",
        "",
    ),
    "energy_direction": (
        "Gibt vor, wie sich die Energie über das ganze Set entwickeln soll.",
        "Automatisch: steigt bis zum Höhepunkt und klingt dann ab. Aufbauen: steigt bis zum Schluss. Abbauen: fällt bis zum Schluss. Halten: bleibt beim Durchschnitt deiner Titel.",
        "Aufbauen fürs Warm-up, Abbauen für den Ausklang, Automatisch für ein ganzes Set.",
        "",
    ),
    "peak_position": (
        "Der Zeitpunkt, an dem das Set am meisten Energie haben soll.",
        "70 % heißt: nach gut zwei Dritteln. 40 % früh, 80 % spät. Bei Context Flow wirkt der Wert nur, wenn die Richtung auf Automatisch steht.",
        "Passt den Spannungsbogen an deinen Auftritt an. Die Zeitlinie markiert den Höhepunkt dort.",
        "",
    ),
    "target_energy_enabled": (
        "Statt eines Verlaufs zielt jeder Abschnitt auf dieselbe Energie.",
        "Ein, dann unten den Zielwert wählen. Richtung und Höhepunkt wirken dann nicht mehr.",
        "Für Sets, die gleichmäßig bleiben sollen, etwa Bar oder Hintergrund.",
        "",
    ),
    "target_energy": (
        "Die Energie, die bei fester Zielenergie angestrebt wird.",
        "0 ist sehr ruhig, 100 maximal. Nur bedienbar, wenn Feste Zielenergie auf Ein steht.",
        "Legt das Niveau fest. Es ist ein Wunschwert: Titel nahe daran bekommen Vorrang.",
        "",
    ),
    "harmonic_strictness": (
        "Wie hart gewagte Tonartwechsel abgewertet werden.",
        "7 ist der Normalwert. 8 bis 10 zieht gewagten Wechseln immer mehr Punkte ab. Unter 7 ändert sich fast nichts, nur ganz fremde Tonarten bekommen ein paar Punkte mehr.",
        "Höher stellen, wenn Übergänge schief klingen und deine Auswahl groß genug ist.",
        "",
    ),
    "allow_experimental": (
        "Erlaubt zwei zusätzliche Wechsel: 4 und 7 Schritte weiter auf dem Camelot-Rad, zum Beispiel 8A zu 12A oder 8A zu 3A.",
        "Ein: diese Wechsel zählen als gewagt, aber brauchbar. Aus: sie gelten als unpassend.",
        "Für bewusste Energie- oder Stimmungssprünge. Wenn du auf Nummer sicher gehst, Aus.",
        "",
    ),
    "genre_mixing": (
        "Ob die Strategie nach Genre-Nähe sortieren darf.",
        "Ein: verwandte Genres werden aneinandergereiht. Aus: Genre Flow sortiert wie Harmonic Flow, Context Flow vergibt keinen Genre-Bonus.",
        "Aus, wenn dein Ordner ohnehin nur ein Genre enthält.",
        "",
    ),
    "genre_weight": (
        "Wie stark die Genre-Ähnlichkeit die Reihenfolge bestimmt.",
        "0 %: Genre zählt nicht zusätzlich. 30 % ist der Normalwert. 100 %: Genre gibt bei Genre Flow die Richtung vor.",
        "Höher, um Stilbrüche zu vermeiden. Tiefer, wenn gute Übergänge wichtiger sind als das Genre.",
        "",
    ),
    "kandidaten_groove_weight": (
        "Wie gut Rhythmus von Bass und Anschlägen beider Titel ineinandergreift.",
        "Höher: Mixpunkte mit passendem Rhythmus gewinnen. Normalwert 26 %.",
        "Gegen holprige, stolpernde Blenden.",
        "Die fünf Werte sind Anteile an der Note eines Mixpunkts. Den Rest teilen sich Tonart, Tempo, Energie, Genre und Aufbau. Zusammen müssen die fünf unter 100 % bleiben.",
    ),
    "kandidaten_bass_weight": (
        "Ob der Bass durchläuft und ob sich Kick und Bass beider Titel in die Quere kommen.",
        "Höher, wenn Übergänge matschig oder dröhnend klingen. Normalwert 7 %.",
        "Für saubere Bässe in der Blende.",
        "Die fünf Werte sind Anteile an der Note eines Mixpunkts. Den Rest teilen sich Tonart, Tempo, Energie, Genre und Aufbau. Zusammen müssen die fünf unter 100 % bleiben.",
    ),
    "kandidaten_timbre_weight": (
        "Wie ähnlich Mitten und Höhen klingen.",
        "Höher: lieber Stellen mit ähnlichem Klangcharakter. Normalwert 4 %.",
        "Damit der Wechsel klanglich weniger auffällt.",
        "Die fünf Werte sind Anteile an der Note eines Mixpunkts. Den Rest teilen sich Tonart, Tempo, Energie, Genre und Aufbau. Zusammen müssen die fünf unter 100 % bleiben.",
    ),
    "kandidaten_mood_weight": (
        "Ob Stimmung sowie Dur und Moll zusammenpassen.",
        "Höher, wenn die Atmosphäre beim Wechsel nicht kippen soll. Normalwert 4 %.",
        "Für einen durchgehenden Charakter im Set.",
        "Die fünf Werte sind Anteile an der Note eines Mixpunkts. Den Rest teilen sich Tonart, Tempo, Energie, Genre und Aufbau. Zusammen müssen die fünf unter 100 % bleiben.",
    ),
    "kandidaten_loudness_weight": (
        "Der Lautstärkeunterschied genau an der Übergangsstelle.",
        "Höher: Stellen mit ähnlicher Lautheit gewinnen. Normalwert 6 %.",
        "Weniger Nachregeln am Gain beim Auflegen.",
        "Die fünf Werte sind Anteile an der Note eines Mixpunkts. Den Rest teilen sich Tonart, Tempo, Energie, Genre und Aufbau. Zusammen müssen die fünf unter 100 % bleiben.",
    ),
    "weights_reset": (
        "Setzt die fünf Werte auf die Standardbasis zurück.",
        "Ein Klick. Andere Einstellungen bleiben, wie sie sind.",
        "Wenn du dich verstellt hast.",
        "",
    ),
}
