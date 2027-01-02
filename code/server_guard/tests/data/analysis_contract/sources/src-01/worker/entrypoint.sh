#!/bin/sh
exec python worker.py --queue "$QUEUE_NAME"
