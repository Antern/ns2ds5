# SPDX-License-Identifier: MIT
import os
import tempfile
import threading
import unittest
from unittest import mock

from ns2ds5 import quiet
from ns2ds5.quiet import event_nodes


class QuietTest(unittest.TestCase):
    def test_event_nodes(self):
        with tempfile.TemporaryDirectory() as sysfs:
            for name in ("event27", "js1"):
                os.makedirs(os.path.join(sysfs, "hidraw0/device/input/input90", name))
            self.assertEqual(event_nodes("/dev/hidraw0", sysfs), ["/dev/input/event27"])
            self.assertEqual(event_nodes("/dev/hidraw1", sysfs), [])
            # SDL reads these itself; a grab would shut it out
            self.assertEqual(event_nodes("/dev/input/event27", sysfs), [])
            self.assertEqual(event_nodes("", sysfs), [])

    def test_waits_for_access(self):
        with tempfile.NamedTemporaryFile() as node, mock.patch.object(quiet.fcntl, "ioctl") as grab:
            os.chmod(node.name, 0)
            timer = threading.Timer(0.05, os.chmod, (node.name, 0o600))
            timer.start()
            quiet._grab(node.name).close()
            timer.join()
            grab.assert_called_once()


if __name__ == "__main__":
    unittest.main()
