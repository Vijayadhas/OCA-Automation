import socket
import unittest

from helpers import settings

from app.server import create_server


class PortFallbackTest(unittest.TestCase):
    def test_uses_the_next_port_when_the_configured_one_is_taken(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        taken = blocker.getsockname()[1]
        try:
            server, app = create_server(settings(POC_PORT=str(taken)), fallback_ports=(taken, 0))
            try:
                self.assertNotEqual(server.server_address[1], taken)
            finally:
                server.server_close()
                app.store.close()
        finally:
            blocker.close()

    def test_error_when_no_port_can_be_opened(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        taken = blocker.getsockname()[1]
        try:
            with self.assertRaises(OSError) as caught:
                create_server(settings(POC_PORT=str(taken)), fallback_ports=())
            self.assertIn(str(taken), str(caught.exception))
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
