# Umgebung-Pipeline: Aufnahmen → Gaussian Splat (PLY)

Erzeugt aus Aufnahmen eines realen Raums (Videos, Fotos, 360°-Aufnahmen) eine 3D-Rekonstruktion als Gaussian Splat
(`scene.ply`) und dazu die Kameraposen. Drei Docker-Container arbeiten nacheinander auf einem gemeinsamen
Job-Ordner. Ein- und Ausgabe, Fortschritt und Fehler sind verbindlich in [`vertrag/VERTRAG.md`](vertrag/VERTRAG.md)
beschrieben, maschinenlesbar in `umgebung/schemas/`.

## Ablauf

| Schritt | Image | Aufgabe | Hardware |
|---|---|---|---|
| 1 | `umgebung-preprocess` | Einzelbilder aus Videos, Unschärfefilter, 360° → Perspektivansichten (Würfelseiten) | CPU |
| 2 | `umgebung-colmap` | Kamerapositionen mit COLMAP, Ausrichtung (+Z oben), Entzerrung | NVIDIA-GPU |
| 3 | `umgebung-fvdb` | Gaussian-Splatting-Training mit fVDB Reality Capture, Export als PLY | NVIDIA-GPU |

```
<job>/input/manifest.json + input/media/…    vom Aufrufer angelegt
        │  preprocess → colmap → fvdb           je ein Container, alle mit <job> unter /job
        ▼
<job>/output/scene.ply, result.json, dataset/, …
```

## Voraussetzungen

- Docker mit NVIDIA Container Toolkit
- NVIDIA-GPU ab Ampere (Compute Capability 8.0), Treiber ab 575 (das COLMAP-Image nutzt CUDA 12.9)
- Zum Bauen Internetzugang (Basis-Images, PyPI, PyTorch- und fVDB-Paketindex). Zur Laufzeit wird kein Internet
  gebraucht.

## Bauen

```bash
scripts/build.sh                     # Images umgebung-{preprocess,colmap,fvdb}:1.1.0
scripts/build.sh 123456789012.dkr.ecr.eu-central-1.amazonaws.com/umgebung   # mit Registry-Präfix, danach docker push
TAG=1.1.1 scripts/build.sh           # anderer Tag
```

Der Build des fVDB-Images prüft am Ende selbst, ob PyTorch mit CUDA 12.8 und alle verwendeten fVDB-Klassen
vorhanden sind, und legt die Modellgewichte für die Qualitätsmetrik ab.

## Job-Ordner

```
<job>/
├── input/manifest.json     Auftrag, Schema umgebung/schemas/manifest.schema.json
├── input/media/…           Videos, Fotos, 360°-Aufnahmen
├── output/                 Ergebnisse
├── progress.jsonl          Fortschritt, eine JSON-Zeile je Ereignis
├── logs/                   Protokolle je Stufe
└── work/                   Zwischenstände
```

Minimales Manifest:

```json
{
  "contract": "umgebung.input/v1",
  "project_id": "beispielprojekt",
  "job_id": "job-0001",
  "media": [
    {"path": "media/rundgang.mp4", "kind": "video", "projection": "perspective"},
    {"path": "media/pano_01.jpg", "kind": "image", "projection": "equirectangular"}
  ]
}
```

`projection` ist `perspective` für normale Kameras und `equirectangular` für 360°-Aufnahmen (Seitenverhältnis 2:1).
Formate, Mindestauflösungen und Optionen stehen im Vertrag, Abschnitt 2. Weitere Beispiele: `vertrag/beispiele/`.

Ergebnisse in `output/`:

| Datei | Inhalt |
|---|---|
| `scene.ply` | Gaussian Splats (übliches 3DGS-PLY-Format, dazu Metadaten von fVDB) |
| `result.json` | Status, Fehler, Warnungen, Kennzahlen, Versionen, immer vorhanden |
| `dataset/` | `images/` (alle Bilder in einem Ordner) und `sparse/` im COLMAP-Format, entzerrt |
| `sparse_points.ply` | Punktwolke aus COLMAP |
| `cameras.json` | Kameraposen und Intrinsik je Bild |
| `checkpoint.pt` | Trainingsstand (optional) |

Koordinatensystem: rechtshändig, +Z oben, kein metrischer Maßstab (Vertrag, Abschnitt 4.3).

## Container aufrufen

```bash
docker run --rm                          -v <job>:/job umgebung-preprocess:1.1.0
docker run --rm --gpus all               -v <job>:/job umgebung-colmap:1.1.0
docker run --rm --gpus all --shm-size=8g -v <job>:/job umgebung-fvdb:1.1.0
```

| Thema | Verhalten |
|---|---|
| Job-Ordner | als `/job` einbinden (alternativ `--job-dir <pfad>` oder Umgebungsvariable `UMGEBUNG_JOB_DIR`) |
| Reihenfolge | preprocess → colmap → fvdb. Jede Stufe ist wiederholbar und überschreibt nur ihre eigenen Zwischenstände. |
| Exit-Code | 0 Erfolg, 1 technischer Fehler (Wiederholen sinnvoll), 2 Problem mit den Aufnahmen (Wiederholen zwecklos), 3 abgebrochen |
| Fortschritt | JSON-Zeilen auf stdout und in `progress.jsonl`, Schema `umgebung/schemas/progress-event.schema.json` |
| Ergebnis | `output/result.json` bei Erfolg, Fehler und Abbruch, Schema `umgebung/schemas/result.schema.json` |
| Abbruch | SIGTERM an den Container. Die Stufe beendet laufende Programme und schreibt nach höchstens etwa 10 s `status: cancelled`. |
| Benutzer | als root oder mit beliebiger Benutzer-ID (`--user`), der Job-Ordner muss für diese ID beschreibbar sein |
| Netzwerk | zur Laufzeit nicht nötig |

## Integration in AWS (Vorschlag)

- **Images:** in Amazon ECR ablegen (`scripts/build.sh <ecr-präfix>`, danach `docker push`).
- **Rechnen:** drei AWS-Batch-Jobdefinitionen. preprocess auf CPU-Instanzen, colmap und fvdb auf GPU-Instanzen ab
  Ampere (z. B. g5, g6, g6e) mit einem AMI, dessen NVIDIA-Treiber mindestens Version 575 hat. Für fvdb unter
  `linuxParameters` `sharedMemorySize` auf 8192 (MiB) setzen.
- **Reihenfolge:** AWS Step Functions startet die drei Jobs nacheinander und wertet nach jeder Stufe den Exit-Code
  bzw. `output/result.json` aus.
- **Job-Ordner:** muss allen drei Stufen gemeinsam zur Verfügung stehen, z. B. als Amazon-EFS-Volume unter `/job`.
  Alternativ vor jeder Stufe aus S3 holen und danach zurückschreiben. Eingang und Ergebnisse dauerhaft in S3 ablegen.
- **Wiederholungen:** `retryStrategy` mit `evaluateOnExit`: Exit-Code 1 wiederholen, 2 und 3 nicht.
- **Abbruch:** `TerminateJob` schickt SIGTERM, die Stufe meldet dann `cancelled`.
- **Fortschritt:** stdout landet in CloudWatch Logs. Jede Zeile mit dem Feld `"event"` ist ein Fortschrittsereignis.
- **Netzwerk:** Die Container brauchen zur Laufzeit kein Internet. Damit Instanzen in einem privaten Subnetz die
  Images laden können, sind VPC-Endpunkte für ECR und S3 nötig.

## Konfiguration

Standardwerte stehen in `umgebung/defaults.json`. Pro Job lassen sie sich im Manifest unter `options`
überschreiben (nur vorhandene Schlüssel, siehe Schema). Häufig gebraucht:

| Option | Standard | Wirkung |
|---|---|---|
| `training.step_budget` | 60000 | Trainingsschritte (weniger = schneller, gröber) |
| `training.train_max_long_side` | 1600 | Bildgröße im Training, kleiner bei zu wenig GPU-Speicher |
| `preprocess.video.select_fps` | 2.0 | Einzelbilder pro Sekunde Video |
| `colmap.matcher`, `colmap.mapper` | auto | Matching- und Mapping-Verfahren von COLMAP |

## Versionen

Fest gepinnt und aufeinander abgestimmt. Nur gemeinsam ändern und mit einem Testjob prüfen.

| Komponente | Version | Festgelegt in |
|---|---|---|
| COLMAP | 4.2.0.dev0 (Commit fff58c7), offizielles Image `colmap/colmap@sha256:b809882552887b6471094dcadd2f2eb01656b010663564c43a5e7f04c0a08f2f` | `docker/colmap.Dockerfile` |
| pycolmap (liest nur) | 4.2.0 | `requirements/colmap.txt` |
| fVDB Reality Capture / fvdb-core | 0.4.0 / 0.4.2+pt210.cu128 | `docker/fvdb.Dockerfile` |
| PyTorch | torch 2.10.0, torchvision 0.25.0 (CUDA 12.8) | `docker/fvdb.Dockerfile` |
| Basis fVDB | `nvidia/cuda:12.8.0-cudnn-runtime-ubuntu22.04` (per Digest), Python 3.10 | `docker/fvdb.Dockerfile` |
| Vorverarbeitung | Python 3.12, ffmpeg, OpenCV | `docker/preprocess.Dockerfile`, `requirements/preprocess.txt` |

Für reproduzierbare Builds lässt sich die Paketliste eines getesteten fVDB-Images festschreiben, siehe
`requirements/fvdb-constraints.txt`.

## Lokal testen

```bash
scripts/new_job.sh /pfad/zu/aufnahmen ~/umgebung-jobs/test1   # Dateien kopieren, manifest.json erzeugen
scripts/run_job.sh ~/umgebung-jobs/test1                      # alle drei Stufen
STAGES=fvdb scripts/run_job.sh ~/umgebung-jobs/test1          # nur einzelne Stufen wiederholen
```

`new_job.sh` erkennt 360°-Aufnahmen am Seitenverhältnis 2:1 und überspringt ungeeignete Dateien mit Begründung.
Projektion erzwingen mit drittem Argument `perspective` oder `equirectangular`, Schnelltest mit kürzerem Training:
`STEPS=15000 scripts/new_job.sh …`. Die Skripte starten die Container mit der eigenen Benutzer-ID.

## Entwicklung (ohne GPU)

```bash
pip install -r requirements/dev.txt
pytest tests                                         # fVDB-Stufe mit Attrappen, COLMAP-Test mit COLMAP_BIN
python tests/make_test_jobs.py /tmp/umgebung-tests   # synthetische Testjobs (Video, 360°-Fotos, 360°-Video)
```

Für die COLMAP-Stufe ohne Docker eignet sich COLMAP 4.2.0 von conda-forge (CPU), das dem gepinnten Stand am
nächsten liegt.

## Ordner

```
umgebung/            Python-Paket (in allen Containern)
  preprocess/        Stufe preprocess
  colmap_stage/      Stufe colmap
  fvdb_stage/        Stufe fvdb
  common/            Job-Ordner, Bildnamen, Fortschritt, Fehler, result.json
  tools/             new_job: Job-Ordner aus einem Ordner mit Aufnahmen anlegen (lokale Tests)
  schemas/           JSON-Schemas des Vertrags
  defaults.json      Standardparameter (über manifest.options änderbar)
docker/              Dockerfiles der drei Container
scripts/             build.sh, new_job.sh, run_job.sh
vertrag/             VERTRAG.md und Beispiele
tests/               Tests und synthetische Testszene
```
