from service import Service


def test_handle():
    assert Service().handle(" value ") == "value"
