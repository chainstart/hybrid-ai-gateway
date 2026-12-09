from hybrid_gateway.stream_buffer import StreamRestoreBuffer


def test_stream_buffer_split_placeholder():
    buf = StreamRestoreBuffer({"<PHONE_a3f9>": "13812345678"})
    chunks = ["请联系 ", "<PHO", "NE_a3", "f9>", " 处理订单"]
    out = "".join(buf.feed(c) for c in chunks) + buf.flush()
    assert out == "请联系 13812345678 处理订单"


def test_stream_buffer_non_matching_lt():
    buf = StreamRestoreBuffer({"<PHONE_a3f9>": "13812345678"})
    chunks = ["x < ", "y and <PHONE_a3f9>"]
    out = "".join(buf.feed(c) for c in chunks) + buf.flush()
    assert out == "x < y and 13812345678"


def test_stream_buffer_flush_returns_held_partial_prefix():
    buf = StreamRestoreBuffer({"<PHONE_a3f9>": "13812345678"})
    assert buf.feed("结尾 <PHO") == "结尾 "
    assert buf.flush() == "<PHO"
