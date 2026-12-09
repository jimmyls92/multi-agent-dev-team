# flask-echo-api

Small Flask API with two routes:

- `GET /health` → returns `{"status":"ok"}`
- `POST /echo` → echoes JSON objects and arrays

## Run locally

1. Create and activate a Python 3.11 environment.
2. Install Flask.
3. Start the app:

```bash
python app.py
```

The server runs on `http://127.0.0.1:5000` by default.

## Example requests

### Health check

```bash
curl -i http://127.0.0.1:5000/health
```

### Echo JSON object

```bash
curl -i -X POST http://127.0.0.1:5000/echo \
  -H 'Content-Type: application/json' \
  -d '{"message":"hello","count":2}'
```

### Echo JSON array

```bash
curl -i -X POST http://127.0.0.1:5000/echo \
  -H 'Content-Type: application/json' \
  -d '[1,2,3]'
```

### Invalid JSON / scalar bodies

`POST /echo` returns HTTP 400 with a JSON error message if the body is missing, malformed, or is a scalar value.
