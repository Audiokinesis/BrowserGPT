import json
import unittest
from unittest.mock import Mock, patch

import automation


class CdpSendTests(unittest.TestCase):
    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        self.first = Mock()
        self.second = Mock()
        self.start_patch(patch.object(automation, "_cdp_ws", self.first))
        self.start_patch(patch.object(automation, "_cdp_msg_id", 0))
        self.start_patch(patch.object(automation.time, "sleep"))
        self.connect = self.start_patch(patch.object(automation, "_cdp_connect"))
        self.connect.side_effect = self.reconnect

    def reconnect(self):
        # Stop even a broken retry loop without hitting Python's recursion limit.
        if self.connect.call_count > 1:
            self.fail("unexpected second reconnect")
        automation._cdp_ws = self.second
        return True

    def test_repeated_receive_failure_stops_after_one_reconnect(self):
        self.first.recv.side_effect = ConnectionResetError()
        failure = TimeoutError("no reply")
        self.second.close.side_effect = OSError("already disconnected")
        self.second.recv.side_effect = failure

        with self.assertRaisesRegex(RuntimeError, "Page.enable.*2 attempts") as caught:
            automation._cdp_send("Page.enable")

        self.assertIs(caught.exception.__cause__, failure)
        self.connect.assert_called_once_with()
        self.first.close.assert_called_once_with()
        self.second.close.assert_called_once_with()
        self.assertIsNone(automation._cdp_ws)

    def test_send_failure_retries_with_new_id_and_ignores_unrelated_messages(self):
        self.first.send.side_effect = BrokenPipeError()
        self.second.recv.side_effect = [
            '{"method":"Page.loadEventFired"}', '{"id":1}', '{"id":2,"result":{}}'
        ]

        result = automation._cdp_send("Page.reload", {"ignoreCache": True})

        self.assertEqual(result, {"id": 2, "result": {}})
        payload = json.loads(self.second.send.call_args.args[0])
        self.assertEqual(payload, {"id": 2, "method": "Page.reload", "params": {"ignoreCache": True}})
        self.assertIs(automation._cdp_ws, self.second)
        self.second.close.assert_not_called()

    def test_failed_reconnect_stops_immediately(self):
        self.connect.side_effect = None
        self.connect.return_value = False
        self.first.send.side_effect = BrokenPipeError()

        with self.assertRaisesRegex(RuntimeError, "Page.enable.*reconnect") as caught:
            automation._cdp_send("Page.enable")

        self.assertIsInstance(caught.exception.__cause__, BrokenPipeError)
        self.connect.assert_called_once_with()
        self.assertIsNone(automation._cdp_ws)

    def test_protocol_error_is_returned_without_replaying_command(self):
        response = {"id": 1, "error": {"code": -32601, "message": "Unknown method"}}
        self.first.recv.return_value = json.dumps(response)

        self.assertEqual(automation._cdp_send("Unknown.method"), response)
        self.connect.assert_not_called()
