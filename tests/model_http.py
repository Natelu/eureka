"""Adapt existing model JSON fixtures to the streamed HTTP response interface."""
import json


def streamed(response):
    response.headers = {}
    response.iter_content.side_effect = lambda **_: iter([json.dumps(response.json()).encode()])
    return response
