"""Container binding is explicit; ordinary local launches stay on loopback."""

import unittest
from unittest.mock import Mock, patch

from skynet_audio import server
from skynet_llm import viewer


class DeploymentTests(unittest.TestCase):
    def test_stt_binding_is_loopback_unless_container_requests_otherwise(self):
        for args, host in (([], "127.0.0.1"), (["--host", "0.0.0.0"], "0.0.0.0")):
            with self.subTest(host=host):
                engine = Mock(model_name="test", device="cpu")
                with (
                    patch.object(server.shutil, "which", return_value="ffmpeg"),
                    patch.object(server, "WhisperEngine", return_value=engine),
                    patch.object(server, "ThreadingHTTPServer") as http,
                ):
                    instance = http.return_value.__enter__.return_value
                    instance.serve_forever.side_effect = KeyboardInterrupt
                    self.assertEqual(server.main(args), 0)
                    self.assertEqual(http.call_args.args[0], (host, 9000))

    def test_viewer_binding_and_port_support_container_mapping(self):
        for args, address in (
            (["viewer"], ("127.0.0.1", 8765)),
            (["viewer", "--host", "0.0.0.0", "--port", "8766"], ("0.0.0.0", 8766)),
        ):
            with (
                self.subTest(address=address),
                patch("sys.argv", args),
                patch.object(viewer, "ThreadingHTTPServer") as http,
            ):
                instance = http.return_value.__enter__.return_value
                instance.server_port = address[1]
                instance.serve_forever.side_effect = KeyboardInterrupt
                with self.assertRaises(KeyboardInterrupt):
                    viewer.main()
                self.assertEqual(http.call_args.args[0], address)
