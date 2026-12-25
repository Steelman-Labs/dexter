"""bind_thread() should accept both bare 'cuda' and indexed 'cuda:N' devices."""

import torch

from dexter_server.runner import bind_thread


def test_bind_thread_accepts_cuda_without_index(monkeypatch):
    seen = []
    monkeypatch.setattr(torch.cuda, "set_device", lambda device: seen.append(device))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)

    bind_thread(torch.device("cuda"))
    assert seen == [0]


def test_bind_thread_keeps_explicit_cuda_index(monkeypatch):
    seen = []
    monkeypatch.setattr(torch.cuda, "set_device", lambda device: seen.append(device))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)

    bind_thread(torch.device("cuda:1"))
    assert seen == [1]
