from flask import Flask, jsonify, request, Response


def create_app() -> Flask:
    app = Flask(__name__)

    @app.get('/health')
    def health() -> tuple[Response, int]:
        return jsonify(status='ok'), 200

    @app.post('/echo')
    def echo() -> tuple[Response, int]:
        if not request.is_json:
            return jsonify(error='Missing JSON body'), 400

        try:
            data = request.get_json(force=True, silent=False)
        except Exception:
            return jsonify(error='Malformed JSON'), 400

        if not isinstance(data, (dict, list)):
            return jsonify(error='Only JSON objects or arrays are allowed'), 400
        return jsonify(data), 200

    return app


app = create_app()


if __name__ == '__main__':
    app.run()
