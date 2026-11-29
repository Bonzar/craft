"""Process-local PreToolUse for the admitted frozen_capture callback."""
import json
from pathlib import Path
import sys


def main():
    try:
        call = json.load(sys.stdin)
        phase = json.loads(Path('.frozen-capture-phase.json').read_text())
        allow = (call.get('hook_event_name') == 'PreToolUse'
                 and call.get('tool_name') == 'frozen_capture'
                 and call.get('session_id') == phase['session']
                 and phase['phase'] == 'research')
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        allow = False
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse',
        'permissionDecision': 'allow' if allow else 'deny',
        'permissionDecisionReason': 'frozen capture read gate',
    }}))


if __name__ == '__main__':
    main()
