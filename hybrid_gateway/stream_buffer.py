"""Streaming SSE placeholder restoration buffer.

Prevents split placeholders (e.g. '<PHO' + 'NE_1>') from leaking un-restored
across streaming token chunks.
"""


class StreamRestoreBuffer:
    """Sliding-window buffer that restores placeholders safely across chunks."""

    def __init__(self, mapping: dict[str, str]):
        self.mapping = mapping
        self.buffer = ""
        self.max_ph_len = max((len(k) for k in mapping), default=0)

    def feed(self, chunk: str) -> str:
        if not self.mapping:
            return chunk
        self.buffer += chunk
        # Restore any complete placeholders already in buffer
        for ph, orig in self.mapping.items():
            if ph in self.buffer:
                self.buffer = self.buffer.replace(ph, orig)

        # Keep trailing partial '<...' prefix if it could still match a placeholder
        last_lt = self.buffer.rfind("<")
        if last_lt != -1 and (len(self.buffer) - last_lt) < self.max_ph_len:
            tail = self.buffer[last_lt:]
            if ">" not in tail and any(ph.startswith(tail) for ph in self.mapping):
                emit = self.buffer[:last_lt]
                self.buffer = tail
                return emit

        emit = self.buffer
        self.buffer = ""
        return emit

    def flush(self) -> str:
        if not self.buffer:
            return ""
        out = self.buffer
        for ph, orig in self.mapping.items():
            out = out.replace(ph, orig)
        self.buffer = ""
        return out
