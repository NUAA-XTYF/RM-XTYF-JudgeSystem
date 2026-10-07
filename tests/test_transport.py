import unittest

from rm_judge_sim.transport import MemoryTransport, SerialTransport, TransportError


class FakeSerial:
    def __init__(self, counts):
        self.counts = iter(counts)
        self.is_open = True
        self.writes = []
        self.closed = False

    def write(self, data):
        self.writes.append(bytes(data))
        count = next(self.counts)
        if isinstance(count, Exception):
            raise count
        return count

    def close(self):
        self.closed = True
        self.is_open = False


class TransportTests(unittest.TestCase):
    def test_memory_requires_open_and_preserves_frame_bytes(self):
        transport = MemoryTransport()
        with self.assertRaises(TransportError):
            transport.write(b"abc")
        transport.open()
        self.assertEqual(transport.write(b"abc"), 3)
        self.assertEqual(transport.frames[-1], b"abc")
        transport.close()
        self.assertFalse(transport.is_open)

    def test_serial_completes_partial_write(self):
        connection = FakeSerial([2, 1, 2])
        options = {}

        def factory(**kwargs):
            options.update(kwargs)
            return connection

        transport = SerialTransport("COM7", serial_factory=factory)
        transport.open()
        self.assertEqual(transport.write(b"abcde"), 5)
        self.assertEqual(connection.writes, [b"abcde", b"cde", b"de"])
        self.assertEqual(options["write_timeout"], 0.2)
        self.assertEqual(options["baudrate"], 115200)
        self.assertEqual(options["url"], "COM7")

    def test_no_progress_or_write_error_closes_connection(self):
        for outcome in [0, None, OSError("disconnected")]:
            with self.subTest(outcome=outcome):
                connection = FakeSerial([outcome])
                transport = SerialTransport("COM7", serial_factory=lambda **_: connection)
                transport.open()
                with self.assertRaises(TransportError):
                    transport.write(b"abc")
                self.assertTrue(connection.closed)
                self.assertFalse(transport.is_open)

    def test_open_failure_is_explicit_and_does_not_retry(self):
        calls = []

        def factory(**kwargs):
            calls.append(kwargs)
            raise OSError("port unavailable")

        transport = SerialTransport("COM7", serial_factory=factory)
        with self.assertRaises(TransportError):
            transport.open()
        self.assertEqual(len(calls), 1)
        self.assertFalse(transport.is_open)


if __name__ == "__main__":
    unittest.main()
