#!/usr/bin/env python3
#
# tools/integration-gate/queue/sink.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Throwaway SMTP peer of the queue gate: ``accept`` takes and discards a message, ``stall`` hangs.

It logs only the running count of delivered messages, never an address or any message data.
"""

import socketserver
import sys
import time

PORT = 25
LINE_LIMIT = 4096
ARGS = 2
VERB_LENGTH = 4
STALL_SECONDS = 3600
_delivered = 0


class Handler(socketserver.StreamRequestHandler):
    mode = "accept"

    def reply(self, text: str) -> None:
        self.wfile.write(f"{text}\r\n".encode("ascii"))
        self.wfile.flush()

    def handle(self) -> None:
        global _delivered  # noqa: PLW0603 the sink counts across connections
        self.reply("220 sink.example.test ESMTP")
        if self.mode == "stall":
            time.sleep(STALL_SECONDS)
            return
        in_data = False
        while line := self.rfile.readline(LINE_LIMIT):
            if in_data:
                if line == b".\r\n":
                    in_data = False
                    _delivered += 1
                    print(f"delivered {_delivered}", flush=True)
                    self.reply("250 2.0.0 queued")
                continue
            command = line[:VERB_LENGTH].upper()
            if command == b"DATA":
                in_data = True
                self.reply("354 end with a lone dot")
            elif command == b"QUIT":
                self.reply("221 bye")
                return
            elif command in (b"EHLO", b"HELO", b"MAIL", b"RCPT", b"RSET", b"NOOP"):
                self.reply("250 ok")
            else:
                self.reply("502 not implemented")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main(argv: list[str]) -> int:
    if len(argv) != ARGS or argv[1] not in ("accept", "stall"):
        print("Usage: sink.py accept|stall", file=sys.stderr)
        return 2
    Handler.mode = argv[1]
    with Server(("0.0.0.0", PORT), Handler) as server:  # noqa: S104 internal gate network only
        print(f"sink {argv[1]} ready", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
