"""Explicit serial connections and an in-memory transport for offline use."""

from collections import deque
from collections.abc import Callable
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
                import serial  # Optional until a real serial connection is requested.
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
