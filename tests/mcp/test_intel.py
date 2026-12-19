import json
from unittest.mock import AsyncMock, Mock

import pytest

from dexter_mcp.adapters import System
from dexter_mcp.config import INTEL_CHOICE, THIS_MAC_CHOICE
from dexter_mcp.server import App
from dexter_mcp.setup import SetupFlow
from dexter_setup.flow import InvalidInput, commit, load_configuration, own_address, this_computer_address
from dexter_setup.settings import DEFAULT_OWN_URL, INTEL_GPU, SavedSetup, Settings


@pytest.fixture
def saved(tmp_path):
    return SavedSetup(tmp_path)


def read(saved):
    return load_configuration(Settings(server_url=None, api_key=None, model=None), saved)


def test_save_reload_and_clear_choice(saved):
    commit(saved, read(saved), this_computer_address(INTEL_GPU))
    assert read(saved).local_device == INTEL_GPU
    commit(saved, read(saved), this_computer_address())
    assert saved.read() == {"url": DEFAULT_OWN_URL, "runs_here": True}
    commit(saved, read(saved), this_computer_address(INTEL_GPU))
    commit(saved, read(saved), own_address(DEFAULT_OWN_URL, None))
    assert saved.read() == {"url": DEFAULT_OWN_URL}
    assert read(saved).local_device is None


def test_old_index_becomes_an_arc_preference(saved):
    saved.path.write_text(json.dumps({"url": DEFAULT_OWN_URL, "runs_here": True, "local_device": "xpu:0"}))
    assert read(saved).local_device == INTEL_GPU


def test_unknown_saved_device_does_not_fall_back(saved):
    saved.path.write_text(json.dumps({"url": DEFAULT_OWN_URL, "runs_here": True, "local_device": "xpu:9"}))
    config = read(saved)
    assert config.error
    assert config.address is None


@pytest.mark.asyncio
@pytest.mark.parametrize("both", [False, True])
async def test_form(both):
    async def ask(_text, form):
        choices = form["properties"]["server"]["enum"]
        assert INTEL_CHOICE in choices
        if both:
            assert choices[0] == THIS_MAC_CHOICE + " (NVIDIA)"
        else:
            assert choices[0] == INTEL_CHOICE
        return {"server": INTEL_CHOICE}

    flow = SetupFlow(ask, Mock(), Mock(), Mock(), offer_this_computer=both, intel_note="XPU")
    assert await flow.run() == this_computer_address(INTEL_GPU)


@pytest.mark.asyncio
async def test_unavailable_choice_is_rejected():
    async def ask(_text, _form):
        return {"server": INTEL_CHOICE}

    with pytest.raises(InvalidInput):
        await SetupFlow(ask, Mock(), Mock(), Mock(), offer_this_computer=True).run()


@pytest.mark.parametrize("saved_device", [None, INTEL_GPU])
def test_saved_device_missing_offers_setup(tmp_path, saved, saved_device):
    commit(saved, read(saved), this_computer_address(saved_device))
    local, intel = (Mock(), None) if saved_device else (None, Mock())
    system = System(Mock(), Mock(), Mock(), Mock(), local, None, intel)
    app = App(system, tmp_path, tmp_path, read(saved), saved)
    assert app.setup_note
    assert not app.configured()
    (local or intel).assert_not_called()


@pytest.mark.asyncio
async def test_first_act_reports_the_actual_device(tmp_path, saved):
    commit(saved, read(saved), this_computer_address(INTEL_GPU))
    gpu = "Intel(R) Arc(TM) B580 Graphics (xpu:1)"
    intel = Mock()
    intel.return_value.ensure_running.side_effect = [gpu, None]
    system = System(Mock(), Mock(), Mock(), Mock(), Mock(), None, intel)
    app = App(system, tmp_path, tmp_path, read(saved), saved)
    app.tools = Mock(call=AsyncMock(return_value=[]))
    app.tools.held.return_value = False
    first = await app.call_tool("act", {}, None)
    assert gpu in first[0].text
    assert await app.call_tool("act", {}, None) == []
    system.local.assert_not_called()
