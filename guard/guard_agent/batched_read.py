"""Share a router read only between callers already waiting when it starts."""
from concurrent.futures import Future
from threading import Lock
from time import sleep


class BatchedRead:
    def __init__(self, read):
        self.read = read
        self.pending = None
        self.group_lock = Lock()
        self.router_lock = Lock()

    def __call__(self):
        with self.group_lock:
            leader = self.pending is None
            if leader:
                self.pending = Future()
            group = self.pending
        if leader:
            with self.router_lock:
                # Also collect a burst when the router was idle.
                sleep(0.025)
                with self.group_lock:
                    self.pending = None
                try:
                    group.set_result(self.read())
                except BaseException as error:
                    group.set_exception(error)
        return group.result()
