import time
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.graph import build_graph
from app.providers import Provider


def graph(settings):
    return build_graph(Provider(settings), InMemorySaver(), None), {
        "configurable": {"thread_id": uuid4().hex}
    }


def wait(client, path):
    for _ in range(200):
        data = client.get(path).json()
        if data.get("status") != "running":
            return data
        time.sleep(0.02)
    pytest.fail("worker did not finish")
