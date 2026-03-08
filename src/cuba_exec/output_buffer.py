"""Head+Tail ring buffer for bounded output capture.

Information-theoretic design (Shannon 1948): command output has
high entropy at the extremes (preamble + results/errors) and
low entropy in the middle (progress bars, repetitive logs).

Head captures first 25%, Tail captures last 75% via ring buffer.
Memory: O(C) fixed. Write: O(1) amortized. (Cormen et al., CLRS 4th ed.)
"""


class OutputBuffer:
    """Bounded output buffer with head + tail capture.

    Args:
        capacity: Total buffer capacity in bytes. Default 65536 (64KB).
    """

    __slots__ = (
        "_capacity",
        "_head_limit",
        "_head",
        "_tail",
        "_tail_start",
        "_tail_len",
        "_total_bytes",
    )

    def __init__(self, capacity: int = 65536) -> None:
        if capacity < 256:
            capacity = 256
        self._capacity = capacity
        self._head_limit = capacity // 4  # 25% head
        self._head = bytearray()
        # Ring buffer for tail (75% of capacity)
        tail_capacity = capacity - self._head_limit
        self._tail = bytearray(tail_capacity)
        self._tail_start = 0
        self._tail_len = 0
        self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        """Total bytes received (may exceed capacity)."""
        return self._total_bytes

    @property
    def is_truncated(self) -> bool:
        """Whether output was truncated."""
        return self._total_bytes > self._capacity

    def write(self, data: bytes) -> None:
        """Append data to the buffer.

        Args:
            data: Raw bytes to append.
        """
        if not data:
            return
        self._total_bytes += len(data)

        # Phase 1: Fill head
        if len(self._head) < self._head_limit:
            remaining = self._head_limit - len(self._head)
            self._head.extend(data[:remaining])
            data = data[remaining:]
            if not data:
                return

        # Phase 2: Write to ring buffer (tail)
        tail_cap = len(self._tail)
        if not tail_cap:
            return

        offset = 0
        while offset < len(data):
            write_pos = (self._tail_start + self._tail_len) % tail_cap
            chunk_size = min(len(data) - offset, tail_cap - write_pos)
            self._tail[write_pos : write_pos + chunk_size] = data[
                offset : offset + chunk_size
            ]
            offset += chunk_size
            if self._tail_len + chunk_size <= tail_cap:
                self._tail_len += chunk_size
            else:
                # Ring buffer wrapped — advance start
                overflow = (self._tail_len + chunk_size) - tail_cap
                self._tail_start = (self._tail_start + overflow) % tail_cap
                self._tail_len = tail_cap

    def get_output(self) -> str:
        """Return captured output as UTF-8 text.

        Returns:
            Decoded head + tail with truncation indicator if applicable.
        """
        head_text = bytes(self._head).decode("utf-8", errors="replace")

        if self._tail_len == 0:
            return head_text

        # Reconstruct tail from ring buffer
        tail_cap = len(self._tail)
        if self._tail_len < tail_cap:
            tail_bytes = bytes(self._tail[: self._tail_len])
        else:
            # Ring wrapped: read from start to end
            part1 = bytes(
                self._tail[self._tail_start : self._tail_start + (tail_cap - self._tail_start)]
            )
            part2 = bytes(self._tail[: self._tail_start])
            tail_bytes = part1 + part2

        tail_text = tail_bytes.decode("utf-8", errors="replace")

        if self.is_truncated:
            skipped = self._total_bytes - len(self._head) - self._tail_len
            return (
                f"{head_text}\n"
                f"[... {skipped:,} bytes truncated ...]\n"
                f"{tail_text}"
            )
        return head_text + tail_text
