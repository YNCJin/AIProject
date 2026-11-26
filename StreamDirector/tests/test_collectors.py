from streamdirector.collectors.chzzk import ChzzkAuth, ChzzkCollector, socket_ws_url


def test_chzzk_ws_url():
    assert socket_ws_url("https://ssio08.nchat.naver.com:443?auth=AB") == \
        "wss://ssio08.nchat.naver.com:443/socket.io/?auth=AB&EIO=3&transport=websocket"


async def test_chzzk_event_mapping(tmp_path):
    chats, dons = [], []
    c = ChzzkCollector(ChzzkAuth("id", "secret", "", token_file=tmp_path / "t.json"), chats.append, dons.append,
                       use_client_session=True)
    await c._handle("SYSTEM", {"type": "connected", "data": {"sessionKey": "k"}})
    await c._handle("CHAT", {"senderChannelId": "ch1", "profile": {"nickname": "n"}, "content": "보스 소환",
                             "messageTime": 1700000000000})
    await c._handle("DONATION", {"donatorChannelId": "ch2", "donatorNickname": "d", "payAmount": "10000",
                                 "donationText": "힐 줘"})
    assert c.status["session_key"] == "k" and chats[0].text == "보스 소환" and chats[0].ts == 1700000000
    assert dons[0].amount == 10000 and dons[0].text == "힐 줘"
