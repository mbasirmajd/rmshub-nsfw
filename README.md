# Basir NSFW API (CPU)

A tiny **FastAPI** service that wraps the [notAI‑tech NudeNet](https://github.com/notAI-tech/NudeNet) ONNX detector and exposes the exact contract the Java side ([`NsfwService`](../basir-bot-app/src/main/java/net/igap/basirbot/service/moderation/NsfwService.java)) expects.

- Stateless. Loads one ONNX session at startup and re-uses it for every request.
- CPU-only by default (ONNXRuntime CPU EP). No GPU dependency.
- Two pre-bundled model profiles: **`320n`** (fast) and **`640m`** (heavier, better recall).
- One endpoint that matters: **`POST /infer`** + the `multipart/form-data` field names `f1`, `f2`, ….

If you don't need to dig into internals, the Java side talks to this service automatically; just keep both up.

---

## Architecture at a glance

```mermaid
flowchart LR
  subgraph igap [iGap]
    BotLand[(BotLand API)]
    User((User in group))
  end

  subgraph basir [basir-bot-app  Spring Boot]
    Router[BasirCommandRouter]
    Start[BasirStartCommand]
    Mod[ModerationService]
    Nsfw[NsfwService]
  end

  subgraph nsfw [basir-nsfw-api  FastAPI]
    Lifespan[lifespan startup]
    Detector[NudeDetector ONNX session]
    Infer[POST /infer]
    Ready[GET /ready]
    Health[GET /health]
  end

  User -->|"image in group"| BotLand
  BotLand -->|"webhook RoomMessage"| Router
  Router --> Start --> Mod
  Mod -->|"checkThumbnailScore token"| Nsfw
  Nsfw -->|"FILE_DOWNLOAD selector=LARGE_THUMBNAIL or SMALL_THUMBNAIL"| BotLand
  BotLand -->|"jpeg bytes"| Nsfw
  Nsfw -->|"multipart f1=jpeg"| Infer
  Lifespan -.-> Detector
  Infer --> Detector
  Detector --> Infer
  Infer -->|"{success, prediction}"| Nsfw
  Nsfw -->|"score 0..1 vs room threshold"| Mod
  Mod -->|"delete + warn or kick"| BotLand
```

The `basir-bot-app` is the only client. The service has no auth — keep it on a private network or behind your reverse proxy.

---

## Request / response contract

`POST /infer` — `multipart/form-data`. One file per image, fields named **`f1`**, `f2`, … (numeric suffix is used to order images).

Successful response (200):

```json
{
  "success": true,
  "prediction": [
    [
      { "class": "FEMALE_BREAST_EXPOSED", "score": 0.91, "box": [12, 33, 80, 120] },
      { "class": "FACE_FEMALE",            "score": 0.78, "box": [10, 10, 60,  60] }
    ]
  ]
}
```

Notes on shape:

- `prediction` is a **list of lists**: outer index = uploaded image, inner index = detection on that image.
- Java's `NsfwService` only sends one image at a time (`f1`); it reads `prediction[0]` and computes a single 0…1 score by taking **the maximum confidence among the unsafe classes** declared in `UNSAFE_CLASSES`:
  `ANUS_EXPOSED`, `BUTTOCKS_EXPOSED`, `FEMALE_BREAST_EXPOSED`, `FEMALE_GENITALIA_EXPOSED`, `MALE_GENITALIA_EXPOSED`, `MALE_BREAST_EXPOSED`.
- Other classes (e.g. `FACE_FEMALE`, `BELLY_COVERED`, `FEET_EXPOSED`) are returned but do not contribute to the score.
- That max is then compared to the **per-room** `room_settings.nsfw_threshold` (DB column; default `0.45` for newly bootstrapped rooms).

Failure modes (the service never throws back to the caller):

| HTTP | body                                       | meaning                                                                  |
|------|--------------------------------------------|--------------------------------------------------------------------------|
| 503  | `{"ready": false}` (from `/ready`)         | service is up but model hasn't loaded / warmed up yet                    |
| 503  | `{"success": false, "prediction": []}`     | `/infer` called before warmup finished                                   |
| 400  | `{"success": false, "prediction": []}`     | bad multipart or no `f*` fields                                          |
| 200  | `{"success": false, "prediction": []}`     | internal exception during inference (Java treats as "score unknown")     |

The Java side maps both transport errors and `success:false` to `null` (score unknown) and **does not** count the image as NSFW — better to miss a positive than to ban innocent users on transient errors.

---

## Lifecycle and endpoints

```mermaid
sequenceDiagram
  autonumber
  participant App as FastAPI (uvicorn)
  participant L as lifespan
  participant D as NudeDetector
  participant Client as basir-bot-app

  App->>L: startup
  L->>L: read BASIR_NSFW_MODEL / _MODELS_DIR
  L->>D: load 320n.onnx | 640m.onnx
  L->>D: detect(64x64 warmup jpeg)
  D-->>L: detections discarded
  Note over L: _ready = true
  Client->>App: GET /health
  App-->>Client: 200 {status:"ok"}
  Client->>App: GET /ready
  alt warmup ok
    App-->>Client: 200 {ready:true}
  else not yet
    App-->>Client: 503 {ready:false}
  end
  Client->>App: POST /infer  f1=<jpeg bytes>
  App->>D: detect(bytes)
  D-->>App: list of {class, score, box}
  App-->>Client: 200 {success:true, prediction:[[…]]}
```

| Method | Path     | Description                                                                                              |
|--------|----------|----------------------------------------------------------------------------------------------------------|
| GET    | `/health` | Always `200 {status:"ok"}` if the process is alive. Use it for liveness probes.                          |
| GET    | `/ready`  | `200 {ready:true}` only after the ONNX session loaded **and** a warmup `detect()` succeeded; else `503`. |
| POST   | `/infer`  | Run detection on each `f1`, `f2`, … image. See contract above.                                           |

The Docker healthcheck in `docker-compose.basir.yml` hits `/ready` — so `basir-bot-app` won't start (`depends_on … service_healthy`) until detection actually works.

---

## Model selection

| Profile | ONNX file       | Input | CPU latency vs `320n` | Notes                                                                            |
|---------|-----------------|-------|------------------------|----------------------------------------------------------------------------------|
| `320n`  | `320n.onnx`     | 320×320 | baseline (fastest)   | Lighter weights; cheaper warmup. Good for hot moderation paths.                  |
| `640m`  | `640m.onnx`     | 640×640 | typically **2–4×** slower | Larger weights; better recall on small / blurry thumbnails. Higher startup time. |

Exact numbers vary by CPU cores and ONNX runtime build. First request after startup is hidden behind the warmup in `lifespan`.

Pick at runtime via env (no rebuild needed):

```bash
docker run --rm -p 8000:8000 -e BASIR_NSFW_MODEL=640m basir-nsfw-api:latest
```

---

## Configuration

| env                       | default                       | effect                                                                              |
|---------------------------|-------------------------------|-------------------------------------------------------------------------------------|
| `BASIR_NSFW_MODEL`        | `320n`                        | which ONNX file to load (`320n` or `640m`).                                         |
| `BASIR_NSFW_MODELS_DIR`   | `<package>/model`             | folder containing **both** `320n.onnx` and `640m.onnx`. In Docker: `/app/app/model`. |
| `BASIR_NSFW_MIN_SCORE`    | `0.15`                        | YOLO class-confidence floor before a detection box is kept (server side).          |

The **decision threshold** (whether a score counts as NSFW) lives on the Java side in `room_settings.nsfw_threshold` (per group, default `0.45`). The Python service never decides "is it bad?" — it only returns the raw detections.

Both ONNX files must be present under `app/model/` **before** `docker build` (the Dockerfile does not download weights at build time, so air-gapped hosts work too). You can still switch between them at runtime via `BASIR_NSFW_MODEL`.

---

## Local run

```bash
cd basir-nsfw-api
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export BASIR_NSFW_MODEL=320n              # or 640m
# optional override; default picks app/model under the package
# export BASIR_NSFW_MODELS_DIR="$PWD/app/model"

uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Quick verify (in another terminal):

```bash
curl -sS -o /dev/null -w "ready=%{http_code}\n" http://127.0.0.1:8000/ready
curl -sS -F "f1=@/path/to/test.jpg" http://127.0.0.1:8000/infer | head -c 500 ; echo
```

You should see `ready=200` after a few seconds and a JSON `prediction` on `/infer`.

---

## Docker

The image bundles the whole `app/` package (including `app/model/*.onnx`), so it works offline once built:

```bash
docker build -t basir-nsfw-api:latest -f basir-nsfw-api/Dockerfile basir-nsfw-api
docker run --rm -p 8000:8000 -e BASIR_NSFW_MODEL=640m basir-nsfw-api:latest
# faster CPU:  -e BASIR_NSFW_MODEL=320n
```

For air-gapped servers, you can save and ship the tarball:

```bash
docker save basir-nsfw-api:latest | gzip > basir-nsfw-api_latest.tar.gz
# on the target host:
docker load -i basir-nsfw-api_latest.tar.gz
```

Then run via Compose — `docker-compose.basir.yml` already declares the `basir-nsfw-api` service with `image: ${BASIR_NSFW_API_IMAGE:-basir-nsfw-api:latest}` and a `/ready` healthcheck.

---

## How basir-bot-app uses this

Logic lives in `NsfwService`:

1. Bot receives a group message with an image/video/document attachment (forwarded payloads are unwrapped first in `BasirStartCommand.resolveForwardPayload`).
2. `ModerationService.detect(...)` calls `NsfwService.checkThumbnailScore(token)` **only** when:
   - the message type is media-like (`IMAGE`, `IMAGE_TEXT`, `VIDEO`, `VIDEO_TEXT`, `GIF`, `GIF_TEXT`, `FILE`, `FILE_TEXT`),
   - the message has an `attachment.token`, and
   - the room has `nsfw_enabled = true`.
3. `NsfwService` calls BotLand's `FILE_DOWNLOAD` action twice if necessary — first `LARGE_THUMBNAIL` (better detection), then `SMALL_THUMBNAIL` as a fallback.
4. It POSTs the bytes as `multipart/form-data` with field `f1` to `${BASIR_NSFW_BASE_URL}/infer`.
5. The response is parsed defensively (some proxies return JSON with `Content-Type: application/octet-stream`; this is handled by reading raw bytes and trying JSON parsing).
6. The score is compared to `room_settings.nsfw_threshold`. If the score is `≥` threshold, the message is deleted, the user's strike counter is incremented, and (depending on the strike count) a warning or kick is emitted.

Knobs on the Java side (set via env or `application.yml`):

| key                     | default                  | effect                                          |
|-------------------------|--------------------------|-------------------------------------------------|
| `BASIR_NSFW_BASE_URL`   | `http://localhost:8000`  | base URL of this service.                       |
| `BASIR_NSFW_THRESHOLD`  | `0.45`                   | initial threshold for **new** rooms only.       |
| `BASIR_NSFW_TIMEOUT_MS` | `3000`                   | connect + read timeout for HTTP calls to `/infer`. |

Existing rooms keep their stored `nsfw_threshold` — change them per-room via `/mod` (NSFW menu) or directly in the DB.

For the full bot-side context (entities, sequences, ERD, bootstrap flow), see [`../docs/BASIR_ARCHITECTURE.md`](../docs/BASIR_ARCHITECTURE.md).
