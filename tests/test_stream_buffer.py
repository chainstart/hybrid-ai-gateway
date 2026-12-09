from hybrid_gateway.stream_buffer import StreamRestoreBuffer


def test_stream_buffer_split_placeholder():
    buf = StreamRestoreBuffer({"<PHONE_1>": "13812345678"})
    chunks = ["请联系 ", "<PHO", "NE_1>", " 处理订单"]
    out = "".join(buf.feed(c) for c in chunks) + buf.flush()
    assert out == "请联系 13812345678 处理订单"


def test_stream_buffer_non_matching_lt():
    buf = StreamRestoreBuffer({"<PHONE_1>": "13812345678"})
    chunks = ["x < ", "y and <PHONE_1>"]
    out = "".join(buf.feed(c) for c in chunks) + buf.flush()
    assert out == "x < y and 13812345678"
