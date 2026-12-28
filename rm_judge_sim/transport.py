"""Explicit serial connections and an in-memory transport for offline use."""

from collections import deque
from collections.abc import Callable
from threading import Lock
from typing import Any


class TransportError(OSError):
    """A port could not be opened or a complete frame could not be written."""


class MemoryTransport:
    def __init__(self) -> None:
        self.is_open = False
        self.frames: deque[bytes] = deque(maxlen=5000)

    def open(self) -> None:
        self.is_open = True

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise TransportError("模拟端口尚未打开")
        self.frames.append(bytes(data))
        return len(data)

    def close(self) -> None:
        self.is_open = False


class _LoopbackConnection:
    bytesize = 8
    parity = "N"
    stopbits = 1
    rtscts = xonxoff = dsrdtr = False

    def __init__(self, url: str, baudrate: int) -> None:
        self.url = url
        self.baudrate = baudrate
        self.is_open = True
        self._buffer = bytearray()
        self._lock = Lock()

    @property
    def in_waiting(self) -> int:
        with self._lock:
            return len(self._buffer)

    def write(self, data: bytes) -> int:
        with self._lock:
            if not self.is_open:
                raise TransportError("模拟端口尚未打开")
            self._buffer.extend(data)
            return len(data)

    def read(self, size: int = 1) -> bytes:
        with self._lock:
            if size <= 0:
                return b""
            data = bytes(self._buffer[:size])
            del self._buffer[:size]
            return data

    def close(self) -> None:
        with self._lock:
            self.is_open = False
            self._buffer.clear()


class SerialTransport:
    """No automatic reconnect; opening a connection is always an explicit action."""

    def __init__(self, port: str, baudrate: int = 115200,
                 *, serial_factory: Callable[..., Any] | None = None) -> None:
        if not isinstance(port, str) or not port.strip():
            raise ValueError("串口名称不能为空")
        if not isinstance(baudrate, int) or isinstance(baudrate, bool) or baudrate <= 0:
            raise ValueError("波特率必须是正整数")
        self.port = port
        self.baudrate = baudrate
        self._serial_factory = serial_factory
        self._connection: Any = None

    @property
    def is_open(self) -> bool:
        return self._connection is not None and bool(self._connection.is_open)

    def open(self) -> None:
        if self.is_open:
            return
        self.close()
        try:
            factory = self._serial_factory
            if factory is None:
                try:
                    import serial
                except ModuleNotFoundError as exc:
                    if exc.name != "serial" or self.port != "loop://":
                        raise
                    self._connection = _LoopbackConnection(self.port, self.baudrate)
                    return
                factory = serial.serial_for_url
            self._connection = factory(url=self.port, baudrate=self.baudrate,
                                       timeout=0, write_timeout=0.2)
            if not self.is_open:
                raise TransportError(f"无法打开串口 {self.port}")
        except Exception as exc:
            self.close()
            if isinstance(exc, TransportError):
                raise
            raise TransportError(f"打开串口 {self.port} 失败: {exc}") from exc

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise TransportError(f"串口 {self.port} 尚未打开")
        total = 0
        try:
            while total < len(data):
                count = self._connection.write(data[total:])
                if not isinstance(count, int) or count <= 0 or count > len(data) - total:
                    raise TransportError(f"串口 {self.port} 未能完整写入帧")
                total += count
            return total
        except Exception as exc:
            self.close()
            if isinstance(exc, TransportError):
                raise
            raise TransportError(f"串口 {self.port} 发送失败: {exc}") from exc

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                # A failed close must not hide the preceding port/write error.
                pass
