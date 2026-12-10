from flask import Flask, jsonify, request

app = Flask(__name__)


@app.get('/health')
def health() -> tuple[object, int]:
    return jsonify({'status': 'ok'}), 200


@app.post('/echo')
def echo() -> tuple[object, int]:
    data = request.get_json(silent=True)
    if data is None:
        return jsonify({'message': 'Request body must be valid JSON'}), 400
    return jsonify(data), 200


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
