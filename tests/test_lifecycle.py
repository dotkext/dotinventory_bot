import threading
import time
import unittest

from dotinventory import ProcessedImage
from dotinventory.lifecycle import LifecycleConfig, ModelLifecycle


class FakeModel:
    def __init__(self) -> None:
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()

    def process(self, payload: bytes) -> ProcessedImage:
        self.calls += 1
        self.gate.wait(5)
        return ProcessedImage(data=b"x", extension="png", width=1, height=1, elapsed_s=0.0)


class Factory:
    def __init__(self) -> None:
        self.models: list[FakeModel] = []

    def __call__(self) -> FakeModel:
        model = FakeModel()
        self.models.append(model)
        return model


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.factory = Factory()

    def make(self, **config) -> ModelLifecycle:
        lifecycle = ModelLifecycle(self.factory, LifecycleConfig(**config))
        self.addCleanup(lifecycle.close)
        return lifecycle

    def test_loads_once_for_repeated_work(self):
        lifecycle = self.make(idle_s=3600)

        lifecycle.process(b"a")
        lifecycle.process(b"b")

        self.assertEqual(len(self.factory.models), 1)
        self.assertTrue(lifecycle.loaded)
        self.assertEqual(lifecycle.status()["loads"], 1)

    def test_unloads_after_the_idle_time(self):
        lifecycle = self.make(idle_s=0.05, min_lifetime_s=0)
        lifecycle.process(b"a")

        self.assertTrue(wait_until(lambda: not lifecycle.loaded))
        self.assertEqual(lifecycle.status()["unloads"], 1)

    def test_active_work_blocks_the_unload(self):
        lifecycle = self.make(idle_s=0.03, min_lifetime_s=0)
        model = self.factory.models[0] if self.factory.models else None
        lifecycle.process(b"warm")
        model = self.factory.models[0]
        model.gate.clear()

        worker = threading.Thread(target=lifecycle.process, args=(b"slow",))
        worker.start()
        self.assertTrue(wait_until(lambda: lifecycle.active == 1, timeout=1))
        time.sleep(0.2)

        self.assertTrue(lifecycle.loaded, "an in-flight image must keep the model")
        model.gate.set()
        worker.join(5)
        self.assertTrue(wait_until(lambda: not lifecycle.loaded))

    def test_min_lifetime_delays_the_unload(self):
        lifecycle = self.make(idle_s=0.01, min_lifetime_s=0.3)
        lifecycle.process(b"a")

        time.sleep(0.1)
        self.assertTrue(lifecycle.loaded)
        self.assertTrue(wait_until(lambda: not lifecycle.loaded, timeout=2))

    def test_eager_loading(self):
        lifecycle = self.make(idle_s=3600, eager=True)
        lifecycle.warmup()

        self.assertTrue(lifecycle.loaded)
        self.assertEqual(len(self.factory.models), 1)

    def test_zero_idle_keeps_the_model(self):
        lifecycle = self.make(idle_s=0, min_lifetime_s=0)
        lifecycle.process(b"a")
        time.sleep(0.1)

        self.assertTrue(lifecycle.loaded)

    def test_close_releases_even_right_after_a_load(self):
        lifecycle = self.make(idle_s=3600, min_lifetime_s=3600)
        lifecycle.process(b"a")

        lifecycle.close()

        self.assertFalse(lifecycle.loaded)
        self.assertEqual(lifecycle.status()["unloads"], 1)

    def test_concurrent_first_requests_share_one_load(self):
        lifecycle = self.make(idle_s=3600)
        workers = [threading.Thread(target=lifecycle.process, args=(b"x",)) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)

        self.assertEqual(len(self.factory.models), 1)


if __name__ == "__main__":
    unittest.main()