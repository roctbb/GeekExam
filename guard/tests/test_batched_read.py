from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock

import pytest

from guard_agent.batched_read import BatchedRead
from guard_agent.rci import RouterError


def test_classroom_burst_shares_a_fresh_read():
    count = 24
    start = Barrier(count)
    source = Mock(return_value=list(range(count)))
    read = BatchedRead(source)

    def pupil(index):
        start.wait(timeout=5)
        return read()[index]

    with ThreadPoolExecutor(count) as pool:
        assert list(pool.map(pupil, range(count))) == list(range(count))
    assert source.call_count == 1
    read()
    assert source.call_count == 2


def test_request_arriving_during_a_failed_read_uses_the_next_observation():
    started, release = Event(), Event()
    def source():
        if not started.is_set():
            started.set()
            assert release.wait(3)
            raise RouterError('unavailable')
        return ['fresh']

    read = BatchedRead(source)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(read)
        assert started.wait(3)
        second = pool.submit(read)
        release.set()
        with pytest.raises(RouterError):
            first.result(timeout=3)
        assert second.result(timeout=3) == ['fresh']
