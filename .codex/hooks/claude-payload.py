#!/usr/bin/env python3
"""Normalize Codex tool payloads for imported local Claude hook scripts."""
import json
import re
import sys


def normalize(data):
    args = data.get('tool_input') or {}
    if isinstance(args, str):
        args = {'patch': args}
    else:
        args = dict(args)
    if 'cmd' in args and 'command' not in args:
        args['command'] = args['cmd']
    patch = args.get('patch') or args.get('input') or ''
    if isinstance(patch, str):
        match = re.search(r'^\*\*\* (?:Add|Update|Delete) File: (.+)$', patch, re.M)
        if match:
            args.setdefault('file_path', match[1])
    data['tool_input'] = args
    response = data.get('tool_response') or {}
    if isinstance(response, str):
        response = {'stdout': response}
    else:
        response = dict(response)
    response.setdefault('stdout', response.get('output', response.get('aggregated_output', '')))
    if 'exit_code' in response:
        response.setdefault('exitCode', response['exit_code'])
    data['tool_response'] = response
    data.setdefault('session_id', data.get('thread_id', ''))
    return data


if __name__ == '__main__':
    if '--self-test' in sys.argv:
        assert normalize({'tool_input': {'cmd': 'pwd'}, 'tool_response': {'output': 'ok', 'exit_code': 0}})['tool_input']['command'] == 'pwd'
        assert normalize({'tool_input': '*** Begin Patch\n*** Update File: test.py\n*** End Patch'})['tool_input']['file_path'] == 'test.py'
        assert normalize({'tool_response': 'ok'})['tool_response']['stdout'] == 'ok'
        print('payload checks passed')
    else:
        json.dump(normalize(json.load(sys.stdin)), sys.stdout)
