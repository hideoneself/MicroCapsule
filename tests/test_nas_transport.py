from starlette.requests import Request

from app.api.nas import _private_http_request


def request(client, host):
    return Request({
        'type': 'http', 'scheme': 'http', 'method': 'POST', 'path': '/api/admin/storage',
        'root_path': '', 'query_string': b'', 'headers': [(b'host', host.encode())],
        'server': (host, 22091), 'client': (client, 12345),
    })


def test_private_lan_client_and_destination():
    assert _private_http_request(request('10.10.10.12', '10.10.10.153'))
    assert _private_http_request(request('192.168.1.12', '172.16.0.8'))


def test_public_or_unparseable_address_is_rejected():
    assert not _private_http_request(request('8.8.8.8', '10.10.10.153'))
    assert not _private_http_request(request('10.10.10.12', 'example.com'))
    assert not _private_http_request(request('10.10.10.12', '8.8.8.8'))
