"""Explicit offline Python entry point. Does not rely on sitecustomize import order."""
import runpy
import sys
import socket
import network_guard
assert socket.create_connection is network_guard.denied
args=sys.argv[1:]
if not args:raise SystemExit(2)
if args[0]=='-m':
    sys.argv=args[1:];runpy.run_module(args[1],run_name='__main__',alter_sys=True)
elif args[0]=='-c':
    sys.argv=['-c',*args[2:]];exec(compile(args[1],'<offline-command>','exec'),{'__name__':'__main__'})
elif args[0]=='-':
    sys.argv=['-',*args[1:]];exec(compile(sys.stdin.read(),'<offline-stdin>','exec'),{'__name__':'__main__'})
else:
    sys.argv=args;runpy.run_path(args[0],run_name='__main__')
