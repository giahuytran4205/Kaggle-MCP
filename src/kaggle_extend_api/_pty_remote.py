"""Executed once in a dedicated ipykernel. Only PTY bytes cross the Comm."""
import base64
import fcntl
import os
import pty
import struct
import termios
import threading

from IPython import get_ipython


def open_channel(kernel):
    target = "kaggle_mcp.pty"
    try:
        from comm import DummyComm, create_comm
    except ImportError:
        pass
    else:
        channel = create_comm(target_name=target)
        if not isinstance(channel, DummyComm):
            return channel
    # Older ipykernel releases manage comms before the standalone comm package
    # existed and leave its factory configured to return a DummyComm.
    from ipykernel.comm import Comm
    return Comm(target_name=target, kernel=kernel)


def start():
    kernel = get_ipython().kernel
    loop = kernel.io_loop
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.chdir("/kaggle/working")
            os.environ.update(TERM="xterm-256color", HISTFILE="/dev/null",
                              PROMPT_COMMAND="((++__kaggle_prompt_id))",
                              PS1=(r"\[\e[1;36m\]\w\[\e[0m\] \[\e[32m\]❯\[\e[0m\] "
                                   r"\[\e]633;KagglePrompt;${__kaggle_prompt_id}\a\]"))
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        finally:
            os._exit(127)

    channel = open_channel(kernel)

    @channel.on_msg
    def receive(message):
        data = message["content"]["data"]
        size = struct.pack("HHHH", data["rows"], data["cols"], 0, 0)
        fcntl.ioctl(master, termios.TIOCSWINSZ, size)
        pending = base64.b64decode(data["bytes"])
        while pending:
            pending = pending[os.write(master, pending):]

    def read():
        try:
            while chunk := os.read(master, 32768):
                loop.add_callback(channel.send, {"bytes": base64.b64encode(chunk).decode()})
        except OSError:
            pass  # PTYs report EIO when the child exits.
        finally:
            os.close(master)
            loop.add_callback(channel.close)

    threading.Thread(target=read, daemon=True).start()


if __name__ == "__main__":
    start()
