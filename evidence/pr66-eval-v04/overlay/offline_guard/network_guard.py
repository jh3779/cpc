"""Extra process-local guard for offline Python tests; not an OS firewall."""
import socket

def denied(*args,**kwargs):
    raise RuntimeError('offline_network_forbidden')

socket.socket.connect=denied
socket.socket.connect_ex=denied
socket.create_connection=denied
socket.getaddrinfo=denied
