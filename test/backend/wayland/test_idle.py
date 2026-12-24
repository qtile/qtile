import pytest

from libqtile import hook, widget
from libqtile.bar import Bar
from libqtile.config import Screen
from libqtile.confreader import Config


class IdleConfig(Config):
    idle_widget = widget.TextBox("False", name="idle")

    def update_widget(inhibited):  # noqa: N805
        IdleConfig.idle_widget.update(f"{inhibited}")

    screens = [Screen(top=Bar([idle_widget], 20))]

    hook.subscribe.idle_inhibitor_change(update_widget)


idle_config = pytest.mark.parametrize("wmanager", [IdleConfig], indirect=True)
pytestmark = pytest.mark.parametrize("test_client", ["idle-client"], indirect=True)


# These tests use an idle timeout of 0, for which the compositor doesn't start a
# timer: the client is idle as soon as it subscribes, and again right after any
# activity. Every idle-client command does a round trip before its "OK", so
# whatever the compositor has sent by then is printed first. Together that makes
# the exact sequence of events predictable, with nothing to wait for.


def test_idle_notify(wmanager, test_client):
    """Test idle messages sent by compositor to clients."""
    assert test_client.send_read_ok("watch 0") == ["idled"]

    # Activity resumes the client, which then immediately goes idle again
    wmanager.c.core.idle_notify_activity()
    assert test_client.send_read_ok("sync") == ["resumed", "idled"]

    # No more messages once unsubscribed
    assert test_client.send_read_ok("unwatch") == []
    wmanager.c.core.idle_notify_activity()
    assert test_client.send_read_ok("sync") == []


def test_idle_inhibit_client(wmanager, test_client):
    """Test idle messages not sent by compositor to clients when inhibited."""
    assert test_client.send_read_ok("inhibit") == []
    assert test_client.send_read_ok("watch 0") == []

    # Remove inhibitor and verify we now get idle messages
    assert test_client.send_read_ok("uninhibit") == ["idled"]


def test_idle_inhibit_qtile(wmanager, test_client):
    """
    Test idle messages not sent by compositor to clients when using internal inhibitor.
    """
    wmanager.c.core.set_idle_inhibitor()
    assert test_client.send_read_ok("watch 0") == []

    # Remove inhibitor and verify we now get idle messages
    wmanager.c.core.remove_idle_inhibitor()
    assert test_client.send_read_ok("sync") == ["idled"]


@idle_config
def test_idle_inhibit_hooks(wmanager, test_client):
    assert wmanager.c.widget["idle"].info()["text"] == "False"
    test_client.assert_ok("inhibit")
    assert wmanager.c.widget["idle"].info()["text"] == "True"
    test_client.assert_ok("uninhibit")
    assert wmanager.c.widget["idle"].info()["text"] == "False"
