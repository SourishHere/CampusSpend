import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qr_svg import format_bits, make_qr_matrix, make_qr_svg, rs_encode


def test_qr_format_bits_matches_iso_18004_vector():
    # ISO/IEC 18004 standard: EC=L (0b01), Mask=0 => 0x77C4 (111011111000100)
    assert format_bits(0b01, 0) == 0b111011111000100


def test_reed_solomon_codewords_have_zero_syndromes():
    # Verify generated EC codewords satisfy polynomial evaluation at roots alpha^0..alpha^(k-1).
    from qr_svg import _GF_EXP, _gf_mul

    data = [0x40, 0xD2, 0x75, 0x47, 0x76, 0x17, 0x32, 0x06, 0x27, 0x26, 0x96, 0xC6, 0xC6, 0x96, 0x70, 0xEC, 0x11, 0xEC, 0x11]
    ec = rs_encode(data, 7)
    codeword = data + ec
    for i in range(7):
        root = _GF_EXP[i]
        val = 0
        for coef in codeword:
            val = _gf_mul(val, root) ^ coef
        assert val == 0


def test_qr_svg_renders_valid_square_matrix():
    url = "https://example.com/join/ABCD1234"
    matrix = make_qr_matrix(url)
    size = len(matrix)
    assert size in (21, 25, 29, 33, 37)
    assert all(len(row) == size for row in matrix)
    # Check top-left finder outer corners are dark.
    assert matrix[0][0] is True
    assert matrix[0][6] is True
    assert matrix[6][0] is True
    assert matrix[6][6] is True
    assert matrix[3][3] is True

    svg = make_qr_svg(url)
    assert svg.startswith("<svg ")
    assert svg.endswith("</svg>")
    assert "<rect " in svg


def test_lambda_handler_serves_health_endpoint():
    _tmp = tempfile.TemporaryDirectory()
    os.environ["SANTASORTED_DB"] = str(Path(_tmp.name) / "lambda-test.db")
    os.environ["FLASK_SECRET_KEY"] = "lambda-test-secret-key"

    import lambda_handler

    event = {
        "rawPath": "/health",
        "rawQueryString": "",
        "headers": {"host": "example.execute-api.ap-south-1.amazonaws.com"},
        "requestContext": {"http": {"method": "GET", "protocol": "HTTP/1.1"}},
    }
    resp = lambda_handler.handler(event)
    assert resp["statusCode"] == 200
    assert '"status":"ok"' in resp["body"]
