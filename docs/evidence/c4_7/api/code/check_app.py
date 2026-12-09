from app import app


client = app.test_client()

responses = []

resp = client.get('/health')
responses.append(('GET /health', resp.status_code, resp.is_json, resp.get_json()))
assert resp.status_code == 200
assert resp.is_json
assert resp.get_json() == {'status': 'ok'}

resp = client.post('/echo', json={'a': 1, 'b': 'x'})
responses.append(('POST /echo object', resp.status_code, resp.is_json, resp.get_json()))
assert resp.status_code == 200
assert resp.is_json
assert resp.get_json() == {'a': 1, 'b': 'x'}

resp = client.post('/echo', json=[1, 2, 3])
responses.append(('POST /echo array', resp.status_code, resp.is_json, resp.get_json()))
assert resp.status_code == 200
assert resp.is_json
assert resp.get_json() == [1, 2, 3]

resp = client.post('/echo', data='not json', content_type='application/json')
responses.append(('POST /echo invalid json', resp.status_code, resp.is_json, resp.get_json()))
assert resp.status_code == 400
assert resp.is_json

resp = client.post('/echo', json=123)
responses.append(('POST /echo scalar', resp.status_code, resp.is_json, resp.get_json()))
assert resp.status_code == 400
assert resp.is_json

print(responses)
