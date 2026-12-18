# Vertrag der Umgebung-Pipeline (Version 1)

Die Pipeline erzeugt aus Aufnahmen einer realen Umgebung (Video, Fotos, 360°) eine Gaussian-Splat-Rekonstruktion
als PLY und dazu die Kameraposen. Ein aufrufendes System (im Folgenden „Aufrufer“) legt den Job-Ordner mit den
Aufnahmen an, startet die drei Stufen nacheinander und übernimmt danach die Ergebnisse.

| Kontrakt | Kennung | Maschinenlesbar |
|---|---|---|
| Eingang (Aufrufer → Pipeline) | `umgebung.input/v1` | `umgebung/schemas/manifest.schema.json` |
| Ausgang (Pipeline → Aufrufer) | `umgebung.output/v1` | `umgebung/schemas/result.schema.json` |
| Fortschritt | `progress.jsonl` | `umgebung/schemas/progress-event.schema.json` |

Beispiele liegen in `vertrag/beispiele/`. Bei Widersprüchen gelten die JSON-Schemas.

---

## 1 Job-Ordner

Jeder Durchlauf arbeitet auf genau einem Job-Ordner. Alle drei Stufen (Container) bekommen ihn als `/job`.

```
<job>/
├── input/                  vom Aufrufer, wird nur gelesen
│   ├── manifest.json
│   └── media/…
├── output/                 Ergebnisse für den Aufrufer (Abschnitt 4)
├── progress.jsonl          Fortschrittsereignisse (Abschnitt 5)
├── logs/                   Protokolle je Stufe (nicht Teil des Vertrags)
└── work/                   Zwischenstände (nicht Teil des Vertrags)
```

Reihenfolge der Stufen: `preprocess` → `colmap` → `fvdb`. Jede Stufe ist wiederholbar: Sie leert ihre eigenen
Zwischenstände und schreibt sie neu.

---

## 2 Eingang

### 2.1 manifest.json

| Feld | Pflicht | Inhalt |
|---|---|---|
| `contract` | ja | immer `"umgebung.input/v1"` |
| `project_id` | ja | Projekt-ID des Aufrufers, frei wählbar, wird in `result.json` übernommen |
| `job_id` | ja | eindeutige Job-ID, Zeichen `A–Z a–z 0–9 . _ -`, höchstens 128 |
| `capture_type` | nein | Aufnahmeart laut Aufrufer: `video`, `photos` oder `360` (nur zur Information) |
| `site`, `note`, `created_at` | nein | Standort, Notiz, Zeitpunkt (nur zur Information) |
| `media[]` | ja | mindestens eine Datei, Felder siehe unten |
| `options` | nein | Überschreibungen der Standardwerte (Abschnitt 2.4) |

Felder je Eintrag in `media[]`:

| Feld | Pflicht | Inhalt |
|---|---|---|
| `path` | ja | relativ zu `input/`, beginnt mit `media/`, darf `input/` nicht verlassen, jede Datei nur einmal |
| `kind` | ja | `video` oder `image` |
| `projection` | ja | `perspective` (normale Kamera) oder `equirectangular` (360°, 2:1) |
| `sha256` | nein | wird geprüft, falls angegeben |
| `label` | nein | Anzeigename |

Der Aufrufer legt die Projektion fest, die Pipeline prüft sie nur nach (360° muss 2:1 sein). Für lokale Tests
erkennt `scripts/new_job.sh` die Projektion automatisch am Seitenverhältnis.

### 2.2 Anforderungen an die Medien

| Art | Formate | Mindestens |
|---|---|---|
| Video | MP4, MOV, M4V, MKV (H.264, HEVC, auch HDR) | 1280 px an der langen Seite, 2 s Dauer |
| Foto | JPG, PNG, HEIC/HEIF | 1280 px an der langen Seite |
| 360°-Video | wie Video, equirektangulär 2:1, fertig gestitcht | 3840 px Breite |
| 360°-Foto | JPG, PNG, HEIC, equirektangulär 2:1 | 3840 px Breite |

Nicht unterstützt sind ungestitchte Dual-Fisheye-Dateien (z. B. `.insv`, `.360`). Sie müssen in der App der Kamera
als equirektanguläres Video oder Foto exportiert werden.

Nach dem Unschärfefilter müssen mindestens **20 Aufnahmepositionen** übrig bleiben. Ein Einzelbild zählt als eine
Position, ein Panorama ebenfalls als eine (obwohl daraus fünf bzw. sechs Ansichten entstehen).

### 2.3 Empfehlungen für die Aufnahme (werden nicht geprüft)

- Langsam und gleichmäßig bewegen, aufeinanderfolgende Bilder sollen sich zu etwa zwei Dritteln überlappen.
- Den Bereich einmal vollständig umrunden und dabei immer wieder zur Mitte des Bereichs blicken.
- Gleichmäßiges Licht, keine automatische Belichtungsumschaltung während der Aufnahme.
- 360°: Kamera am Stab über Kopfhöhe tragen. Bei 360°-Videos wird der Boden unter der Kamera nicht verwendet,
  bei 360°-Fotos schon (Stativ möglichst schmal halten).
- Bewegte Personen und Objekte vermeiden. Sie erscheinen in der Umgebung als Schlieren.

### 2.4 Optionen

Alle Parameter haben Standardwerte in `umgebung/defaults.json`. Unter `options` dürfen nur dort vorhandene
Schlüssel stehen, sonst wird das Manifest abgelehnt. Die wichtigsten:

| Option | Standard | Wirkung |
|---|---|---|
| `preprocess.video.select_fps` | 2,0 | Einzelbilder pro Sekunde Video |
| `preprocess.video_360.select_fps` | 1,0 | Panoramen pro Sekunde 360°-Video |
| `preprocess.blur.relative_threshold` | 0,4 | Unschärfeschwelle relativ zu den Nachbarbildern |
| `preprocess.panorama.image_faces` | alle sechs | Würfelseiten für 360°-Fotos (Abschnitt 3.4) |
| `preprocess.panorama.video_faces` | alle außer `down` | Würfelseiten für 360°-Videos, `down` ist nicht erlaubt |
| `colmap.matcher` / `colmap.mapper` | auto | Matching- und Mapping-Verfahren (Abschnitt 3.5) |
| `training.step_budget` | 60 000 | Obergrenze der Trainingsschritte, 0 = ohne Grenze |
| `training.train_max_long_side` | 1600 | Bildgröße im Training (lange Seite, ungefähr) |

---

## 3 Verarbeitung

Die folgenden Regeln sind verbindlich. Abweichungen sind nur über `options` möglich.

### 3.1 Video → Einzelbilder

1. Das Video wird in gleich lange Zeitfenster geteilt: `select_fps` Fenster pro Sekunde, höchstens `max_frames`
   (400, bei 360° 300). Längere Videos bekommen längere Fenster.
2. Aus jedem Fenster werden `candidates_per_window` (4) Kandidaten dekodiert. Das schärfste Bild wird behalten.
3. Rotations-Metadaten von Smartphones werden angewendet, HDR-Videos (HLG/PQ) werden auf SDR umgerechnet.
4. Bilder werden auf `max_image_size` (3200 px lange Seite) verkleinert, Panoramen auf `max_width` (7680 px).
   Das gilt ebenso für Fotos und 360°-Fotos.

### 3.2 Unschärfefilter

- Maß: Varianz des Laplace-Operators auf dem Graustufenbild, normiert auf 1024 px. Bei Panoramen zählt nur das
  mittlere Band (Neigung −45° bis +45°).
- Ein Bild fällt weg, wenn sein Wert unter **0,4 × Median seiner Nachbarn** liegt (je 5 Bilder davor und danach in
  Aufnahmereihenfolge). Der Vergleich mit den Nachbarn ist nötig, weil der Wert stark vom Bildinhalt abhängt.
- Zusätzlich gilt ein absolutes Minimum (`absolute_min`, standardmäßig aus).
- Bei weniger als 5 Bildern einer Quelle gilt nur das absolute Minimum.
- Der Filter gilt für Video-Frames, Fotos (Reihenfolge nach Dateiname) und Panoramen (ganzes Panorama).

### 3.3 Quellen

- Jedes Video ist eine Quelle.
- Fotos werden nach Kamera, Brennweite und Bildgröße zu Quellen gruppiert, 360°-Fotos nach Bildgröße.
- Eine Quelle entspricht in COLMAP einer Kamera (perspektivisch) bzw. einem Rig aus einer Kamera je Ansicht (360°).
- Quellen heißen `s01`, `s02`, … in der Reihenfolge von `media[]`.

### 3.4 360° → Würfelansichten

Jedes equirektanguläre Panorama (2:1) wird in die Seiten eines Würfels zerlegt: 360°-Fotos in alle sechs Seiten,
jedes ausgewählte Bild eines 360°-Videos in fünf Seiten **ohne „unten“**.

| Ansicht | Kennung | Blickrichtung | Gier | Neigung | 360°-Foto | 360°-Video |
|---|---|---|---|---|---|---|
| vorne | `front` | Bildmitte des Panoramas | 0° | 0° | ja | ja |
| rechts | `right` | | 90° | 0° | ja | ja |
| hinten | `back` | | 180° | 0° | ja | ja |
| links | `left` | | 270° | 0° | ja | ja |
| oben | `up` | senkrecht nach oben, Bildunterkante zeigt nach vorne | 0° | +90° | ja | ja |
| unten | `down` | senkrecht nach unten, Bildoberkante zeigt nach vorne | 0° | −90° | ja | **nein** |

Bei 360°-Videos entfällt „unten“, weil dort Person, Hand oder Stab zu sehen sind. Sie bewegen sich mit der Kamera
und würden in der Umgebung Schlieren erzeugen. Das Schema lässt `down` in `video_faces` nicht zu.

- Jede Ansicht ist eine quadratische Lochkamera mit 90° Bildwinkel. Kantenlänge = Panoramabreite / 4
  (höchstens 2048 px), Brennweite = Kantenlänge / 2, Hauptpunkt in der Bildmitte.
- Die Ansichten überlappen nicht (beim 360°-Foto decken sie die Kugel lückenlos ab). Masken sind daher nicht nötig.
  Nur wenn `fov_deg` über 90° gesetzt wird, überlappen die Ansichten. Dann bekommt jede Ansicht eine Maske für die
  Merkmalssuche, damit jeder Panorama-Punkt nur in einer Ansicht Merkmale liefert. Masken gelten nur für COLMAP.
- Ablage: **alle Bilder in einem gemeinsamen Ordner** `images/`. Würfelansichten heißen
  `<quelle>_<kennung>_<bild>.jpg`, z. B. `s02_front_f000012.jpg`, Perspektivbilder `<quelle>_<bild>.jpg`,
  z. B. `s01_f000012.jpg`. Alle Ansichten eines Panoramas tragen denselben Bildteil (`f000012`).
- Konventionen und Rechenweg entsprechen dem Panorama-Verfahren von COLMAP (`pycolmap.panorama`). Die vier
  waagerechten Ansichten sind identisch mit COLMAPs Vorgabe `PERSPECTIVE_NON_OVERLAPPING`.
- Über `image_faces` bzw. `video_faces` lassen sich weitere Seiten weglassen, z. B. `down` bei 360°-Fotos, wenn
  das Stativ stört.

### 3.5 Kamerapositionen (COLMAP 4.2.0.dev0)

1. Merkmale (SIFT, höchstens 8192 je Bild), ein Lauf je Kamera: jede Perspektivquelle ist eine Kamera (Modell
   `OPENCV`, Intrinsik wird verfeinert), jede Würfelansicht einer 360°-Quelle ebenfalls (`SIMPLE_PINHOLE`, Masken
   nur bei `fov_deg` > 90°).
2. Je 360°-Quelle ein Rig aus den Würfelansichten, zugeordnet über das Namenspräfix (z. B. `s02_front_`):
   Referenz ist „vorne“, die übrigen Ansichten haben bekannte Rotationen, Translation 0 und bekannte Intrinsik.
3. Matching: bis 400 Bilder jedes mit jedem (`exhaustive`), darüber `sequential` mit Schleifenerkennung.
   Ansichten desselben Panoramas werden nicht gegeneinander gematcht.
4. Mapping: unter 1000 Bildern inkrementell, ab 1000 global.
5. Das größte Teilmodell wird verwendet. Es muss **mindestens 20 Bilder und 50 %** aller Bilder enthalten,
   sonst endet der Job mit `SFM_TOO_FEW_REGISTERED`. Unter 80 % gibt es eine Warnung.
6. Ausrichtung: +Z zeigt nach oben (Mittel der Kamera-Oben-Richtungen), Ursprung ist der Median der 3D-Punkte.
   Der Maßstab bleibt unverändert. Die Ansichten „oben“ und „unten“ zählen dabei nicht mit, weil ihre
   Bild-Oben-Richtung waagerecht liegt.
7. Entzerrung (`image_undistorter`) in das Ausgabeformat `dataset/`.

### 3.6 Umgebung (fVDB Reality Capture 0.4.0)

- Training aus `output/dataset` ohne weitere Normierung. Die PLY liegt damit im selben Rahmen wie der Datensatz.
- Vorbereitung der Szene wie `frgs reconstruct`: Bilder verkleinern, Bilder mit höchstens 5 sichtbaren
  3D-Punkten verwerfen, keine Punkte filtern.
- Bildgröße im Training: ganzzahlige Verkleinerung auf etwa 1600 px an der langen Seite.
- 200 Epochen (fVDB-Standard). Übersteigt Bildzahl × Epochen das Schrittbudget (60 000), werden die Epochen
  reduziert (mindestens 30) und alle Zeitpunkte des Trainings im selben Verhältnis verschoben.
- Kameraposen werden im Training leicht nachjustiert (fVDB-Standard). Die justierten Posen stehen in den
  Metadaten von `scene.ply`, `cameras.json` und `dataset/` enthalten die COLMAP-Posen.
- Kugelflächenfunktionen bis Grad 3.

---

## 4 Ausgang

### 4.1 Dateien in `output/`

| Datei | Inhalt | Verwendung |
|---|---|---|
| `result.json` | Status, Fehler, Warnungen, Kennzahlen, Artefakte | immer vorhanden, Abschnitt 4.4 |
| `scene.ply` | Gaussian Splats | 3D-Ansicht, Weitergabe, nachgelagerte Verarbeitung |
| `sparse_points.ply` | Punktwolke aus COLMAP | schnelle Vorschau, Maßstab setzen |
| `cameras.json` | Kameraposen und Intrinsik je Bild | Kamerapfad im Viewer |
| `dataset/` | `images/` (alle Bilder in einem Ordner, Namen wie in Abschnitt 3.4) und `sparse/` im COLMAP-Format, entzerrt (`PINHOLE`) | Eingang für nachgelagerte Verarbeitung, z. B. Objekte trennen |
| `checkpoint.pt` | Trainingsstand von fVDB | optional, zum Weitertrainieren (`frgs resume`) |
| `reports/<stufe>.json` | Bericht je Stufe | Diagnose |

`scene.ply` ist erst vorhanden, wenn die Stufe `fvdb` erfolgreich war. Das Schreiben erfolgt über eine
Temp-Datei, eine halbe PLY entsteht nie.

### 4.2 scene.ply

- PLY, binär (little endian), Element `vertex` mit den Eigenschaften
  `x y z`, `opacity` (Logit), `scale_0..2` (Logarithmus), `rot_0..3` (Quaternion w, x, y, z),
  `f_dc_0..2` und `f_rest_0..44` (Kugelflächenfunktionen bis Grad 3, je Farbkanal).
- Eigenschaften werden über ihre Namen gelesen. Die Reihenfolge ist nicht festgelegt.
- fVDB schreibt Metadaten (Kameras, Normierung) als Kommentare und als zusätzliche Elemente hinter `vertex`.
  Viewer, die nur `vertex` lesen, ignorieren sie. fVDB-Werkzeuge nutzen sie, z. B. für ein Mesh aus den
  Trainingskameras: `frgs mesh-basic output/scene.ply 0.05 -o mesh.ply`.

### 4.3 Koordinatensystem

- Rechtshändig, **+Z oben** (aus der Kamerahaltung geschätzt), Ursprung im Median der COLMAP-Punkte.
- **Kein metrischer Maßstab.** Die Einheit ist beliebig. Wird ein metrischer Maßstab gebraucht, muss er
  nachträglich gesetzt werden, z. B. über eine bekannte Strecke.
- `scene.ply`, `sparse_points.ply`, `cameras.json` und `dataset/sparse` liegen im selben Rahmen.
- `result.json → coordinate_system.transform_from_colmap` ist die 4×4-Matrix vom ursprünglichen COLMAP-Rahmen
  in diesen Rahmen.
- Kameras in `cameras.json`: `camera_to_world` (4×4), Kamera-Achsen x rechts, y unten, z Blickrichtung,
  Pixelkoordinaten nach COLMAP-Konvention (Ursprung in der linken oberen Bildecke).

### 4.4 result.json

| Feld | Inhalt |
|---|---|
| `status` | `succeeded`, `failed` oder `cancelled` |
| `error` | bei Fehler: `category`, `code`, `stage`, `message`, `hint`, `details` |
| `warnings[]` | Hinweise trotz Erfolg (Abschnitt 6.2) |
| `artifacts` | nur bei Erfolg: Pfad, Größe, bei `scene_ply` zusätzlich `sha256`, Anzahl Gaussians |
| `coordinate_system` | Abschnitt 4.3 |
| `metrics` | Kennzahlen zur Anzeige und Qualitätsbeurteilung, z. B. `capture_positions`, `frames_rejected_blur`, `registered_images`, `registered_ratio`, `sparse_points`, `mean_reprojection_error_px`, `gaussians`, `training_seconds` |
| `versions` | Versionen von Pipeline, COLMAP (`colmap`, `colmap_commit`), pycolmap, PyTorch/CUDA und fVDB |
| `duration_seconds` | Rechenzeit aller Stufen zusammen |

`result.json` wird bei Erfolg von der letzten Stufe geschrieben, bei Fehler oder Abbruch von der Stufe, in der es
passiert ist.

---

## 5 Fortschritt

Jede Stufe hängt Ereignisse als JSON-Zeilen an `<job>/progress.jsonl` an und gibt sie zusätzlich auf stdout aus.
Höchstens ein Ereignis alle 2 Sekunden, bei langen Phasen ohne neuen Stand ein Lebenszeichen spätestens nach etwa 40 s.

| Schritt | `step_key` | Anzeigename (`step_name`) | Anteil am Gesamtfortschritt |
|---|---|---|---|
| 1 | `preprocess` | Aufnahmen vorbereiten | 10 % |
| 2 | `colmap` | Kamerapositionen berechnen | 25 % |
| 3 | `training` | Umgebung berechnen | 60 % |
| 4 | `export` | Ergebnis exportieren | 5 % |

Ereignisse: `stage_started`, `step_started`, `progress`, `step_finished`, `warning`, `stage_finished`, sowie zum
Schluss genau eines von `succeeded`, `failed`, `cancelled`. Wichtige Felder: `progress` (gesamt 0–1),
`step_progress` (Schritt 0–1), `eta_seconds` (Restzeit des Schritts, wenn schätzbar), `message`.

---

## 6 Fehler und Warnungen

### 6.1 Fehler

| Kategorie | Bedeutung | Exit-Code | Wiederholen sinnvoll? |
|---|---|---|---|
| `input` | Fehler durch Aufnahmen oder Eingabe | 2 | nein, neue Aufnahmen nötig |
| `technical` | technischer Fehler | 1 | ja |
| `cancelled` | abgebrochen (SIGTERM/SIGINT) | 3 | – |

| Code | Kategorie | Bedeutung |
|---|---|---|
| `MANIFEST_MISSING` | input | `input/manifest.json` fehlt |
| `MANIFEST_INVALID` | input | Manifest verletzt das Schema |
| `MEDIA_MISSING` | input | Datei aus `media[]` fehlt |
| `MEDIA_UNSUPPORTED` | input | Dateiformat nicht erlaubt |
| `MEDIA_UNREADABLE` | input | Datei lässt sich nicht dekodieren |
| `MEDIA_CHECKSUM_MISMATCH` | input | `sha256` stimmt nicht |
| `PANORAMA_NOT_EQUIRECTANGULAR` | input | 360°-Datei ist nicht 2:1 |
| `RESOLUTION_TOO_LOW` | input | Auflösung unter dem Minimum |
| `VIDEO_TOO_SHORT` | input | Video kürzer als 2 s |
| `TOO_FEW_IMAGES` | input | weniger als 20 Aufnahmepositionen nach dem Unschärfefilter |
| `SFM_NO_MODEL` | input | COLMAP findet keine Kamerapositionen |
| `SFM_TOO_FEW_REGISTERED` | input | zu wenige Bilder verortet (Abschnitt 3.5) |
| `STAGE_INPUT_MISSING` | technical | Ergebnis der vorherigen Stufe fehlt |
| `TOOL_FAILED`, `TOOL_MISSING` | technical | COLMAP bzw. ffmpeg abgebrochen oder nicht vorhanden |
| `GPU_UNAVAILABLE` | technical | keine CUDA-GPU im Container |
| `GPU_OUT_OF_MEMORY` | technical | GPU-Speicher reicht nicht |
| `TRAINING_FAILED` | technical | Training ohne Ergebnis |
| `INTERNAL_ERROR` | technical | unerwarteter Fehler |
| `CANCELLED` | cancelled | Abbruch |

### 6.2 Warnungen (Job läuft weiter)

| Code | Bedeutung |
|---|---|
| `MANY_BLURRY_FRAMES` | mehr als 30 % der Bilder verworfen |
| `HDR_TONEMAP_UNAVAILABLE` | HDR-Video ohne Umrechnung verarbeitet |
| `VIDEO_DECODE_INCOMPLETE` | Video nur teilweise lesbar |
| `IMAGES_SKIPPED` | einzelne Bilder unlesbar |
| `LOW_REGISTRATION` | weniger als 80 % der Bilder verortet |
| `MULTIPLE_MODELS` | Aufnahme zerfällt in Teile, nur der größte wird verwendet |
| `TRAINING_SHORTENED` | Training wegen Schrittbudget gekürzt |
| `COLMAP_NO_GPU`, `COLMAP_WITHOUT_CUDA`, `NO_VOCAB_TREE` | COLMAP rechnet auf der CPU bzw. lädt den Vokabelbaum nach |

---

## 7 Versionen

Die Versionen sind fest gepinnt und aufeinander abgestimmt. Änderungen nur gemeinsam und mit einem Testlauf.

| Komponente | Version |
|---|---|
| COLMAP | 4.2.0.dev0, Commit fff58c7 (offizielles Image `colmap/colmap`, per Digest gepinnt, CUDA 12.9) |
| pycolmap (liest nur) | 4.2.0 |
| fVDB Reality Capture / fvdb-core | 0.4.0 / 0.4.2 |
| PyTorch / CUDA (Training) | 2.10.0 / 12.8 |
| Vorverarbeitung | Python 3.12, ffmpeg, OpenCV |

Änderungen, die bestehende Felder entfernen oder ihre Bedeutung ändern, erhöhen die Kontraktversion
(`/v2`). Neue optionale Felder sind innerhalb von `/v1` erlaubt.
