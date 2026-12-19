from unittest.mock import Mock

import pytest
import torch

from dexter_server import intel, runner, server


@pytest.mark.parametrize(
    ("names", "index"),
    [
        (["Intel(R) Graphics", "Intel(R) Arc(TM) B580 Graphics"], 1),
        (["INTEL ARC A770", "Intel Arc A750"], 0),
        (["Intel(R) Arc(TM) B390 GPU"], 0),
    ],
)
def test_arc_uses_the_first_matching_xpu(monkeypatch, names, index):
    monkeypatch.setattr(torch.xpu, "device_count", lambda: len(names))
    monkeypatch.setattr(torch.xpu, "get_device_name", names.__getitem__)
    allocate = Mock()
    monkeypatch.setattr(torch, "ones", allocate)
    assert intel.select_arc() == (f"xpu:{index}", names[index])
    intel.check_arc()
    allocate.assert_called_once_with(1, device=f"xpu:{index}")


@pytest.mark.parametrize("names", [[], ["Intel UHD Graphics"], ["Intel Iris Xe", "Other Arc GPU"]])
def test_an_unavailable_arc_does_not_use_another_gpu(monkeypatch, names):
    monkeypatch.setattr(torch.xpu, "device_count", lambda: len(names))
    monkeypatch.setattr(torch.xpu, "get_device_name", names.__getitem__)
    with pytest.raises(RuntimeError, match="could not find an Intel Arc"):
        intel.select_arc()


def test_worker_binds_the_selected_xpu(monkeypatch):
    select = Mock()
    monkeypatch.setattr(torch.xpu, "set_device", select)
    monkeypatch.setattr(torch, "set_num_threads", Mock())
    runner.bind_thread(torch.device("xpu:1"))
    select.assert_called_once_with(torch.device("xpu:1"))


@pytest.mark.parametrize("bound", [True, False])
def test_report_follows_the_actual_server_binding(tmp_path, monkeypatch, bound):
    report = tmp_path / "device.txt"
    name = "Intel Arc B580"
    label = f"{name} (xpu:1)"
    loaded = Mock()
    monkeypatch.setattr(server, "select_arc", lambda: ("xpu:1", name))
    monkeypatch.setattr(server, "download_model_dir", lambda: tmp_path)
    monkeypatch.setattr(server, "load_runner", loaded)
    monkeypatch.setattr(server, "stop_on_signals", Mock())
    monkeypatch.setattr(server, "read_key", lambda: None)

    async def listen(host, port, on_open):
        assert not report.exists()
        if bound:
            on_open()

    monkeypatch.setattr(server, "SessionServer", Mock(return_value=Mock(run=listen)))
    server.serve.callback("localhost", 8765, "intel-arc", report)
    loaded.assert_called_once_with(tmp_path, "xpu:1")
    if bound:
        assert report.read_text(encoding="utf-8") == label
    else:
        assert not report.exists()
