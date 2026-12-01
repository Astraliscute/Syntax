from pathlib import Path
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


def milliseconds(call, count=30, prepare=None):
    samples = []
    for index in range(count):
        if prepare:
            prepare()
        started = time.perf_counter_ns()
        call()
        samples.append((time.perf_counter_ns() - started) / 1_000_000)
    return round(statistics.median(samples), 4)


def run():
    version = 'version-1234567890abcdef'
    for count in (10000, 50000, 100000):
        flags = {'Flag' + str(index): 4096 + index * 8 for index in range(count)}
        store = SimpleNamespace(revision=1, target_identity=lambda: {'version': version},
            document=lambda **kwargs: {'version': version, 'flags': flags})
        catalog = syntax.OffsetCatalog(store=store)
        catalog.entries()
        refresh = getattr(catalog, 'refresh', catalog.entries)
        print('warm catalog', count, milliseconds(refresh), 'ms')
    with tempfile.TemporaryDirectory() as directory:
        for count in (4096, 16384):
            manager = syntax.ExternalManager(directory, syntax.__file__)
            manager.session = 'a' * 32
            manager.channel = syntax.ExternalUiChannel(directory, manager.session)
            manager._running = lambda: True
            manager.channel.controls_view = lambda active: None
            nodes = [{'address': 65536 + index * 256, 'name': 'Part' + str(index),
                'class': 'Part', 'parent': 65536, 'depth': 1, 'expanded': False} for index in range(count)]
            snapshot = {'state': 'ready', 'explorer': {**syntax.empty_external_explorer(), 'items': nodes}}
            manager.channel.publish_state(snapshot, False, now=0)
            revision = manager.view()['revision']
            print('warm external view', count, milliseconds(lambda: manager.view(revision)), 'ms')

            def prepare():
                snapshot['selected'] = snapshot.get('selected', 0) + 1
                manager.channel.publish_state(snapshot, False, now=snapshot['selected'])

            def changed():
                nonlocal revision
                revision = manager.view(revision)['revision']

            print('changed external view', count, milliseconds(changed, prepare=prepare), 'ms')
        manager = syntax.ExternalManager(directory, syntax.__file__)
        with patch.object(syntax, 'external_runtime', return_value={}) as runtime:
            for index in range(100):
                manager.status()
            print('runtime reads for 100 status calls', runtime.call_count)


if __name__ == '__main__':
    run()
