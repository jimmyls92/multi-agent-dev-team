from app import app


with app.test_client() as client:
    health = client.get('/health')
    assert health.status_code == 200, health.status_code
    assert health.get_json() == {'status': 'ok'}, health.get_json()

    obj_resp = client.post('/echo', json={'a': 1, 'b': 'x'})
    assert obj_resp.status_code == 200, obj_resp.status_code
    assert obj_resp.get_json() == {'a': 1, 'b': 'x'}, obj_resp.get_json()

    str_resp = client.post('/echo', json='hello')
    assert str_resp.status_code == 200, str_resp.status_code
    assert str_resp.get_json() == 'hello', str_resp.get_json()

    num_resp = client.post('/echo', json=123)
    assert num_resp.status_code == 200, num_resp.status_code
    assert num_resp.get_json() == 123, num_resp.get_json()

    empty_resp = client.post('/echo', data='')
    assert empty_resp.status_code == 400, empty_resp.status_code
    assert 'message' in empty_resp.get_json(), empty_resp.get_json()

    malformed_resp = client.post('/echo', data='{bad json', content_type='application/json')
    assert malformed_resp.status_code == 400, malformed_resp.status_code
    assert 'message' in malformed_resp.get_json(), malformed_resp.get_json()

    unsupported_resp = client.post('/echo', data='plain text', content_type='text/plain')
    assert unsupported_resp.status_code == 400, unsupported_resp.status_code
    assert 'message' in unsupported_resp.get_json(), unsupported_resp.get_json()

print('all checks passed')
