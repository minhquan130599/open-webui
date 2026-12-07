"""Offline trace cost audit (does not invoke the model or claim task accuracy).
Run: python -m open_webui.tracker.eval.trace_metrics /path/to/trace-directory
"""
import argparse
import gzip
import json
from collections import Counter
from pathlib import Path


def summarize(root):
    result = {}
    for path in sorted(Path(root).rglob('*.calls.jsonl.gz')):
        calls, inputs, outputs = Counter(), Counter(), Counter()
        seconds = Counter()
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                purpose = row.get('purpose') or 'unknown'
                calls[purpose] += 1
                inputs[purpose] += row.get('in_tokens') or 0
                outputs[purpose] += row.get('out_tokens') or 0
                seconds[purpose] += row.get('seconds') or 0
        result[str(path.relative_to(root))] = {
            'calls': sum(calls.values()), 'input_tokens': sum(inputs.values()),
            'output_tokens': sum(outputs.values()),
            'sum_call_seconds_not_wall_time': round(sum(seconds.values()), 3),
            'by_purpose': {p: {'calls': calls[p], 'input_tokens': inputs[p], 'output_tokens': outputs[p],
                               'seconds': round(seconds[p], 3)} for p in calls},
        }
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory')
    args = parser.parse_args()
    print(json.dumps(summarize(args.directory), ensure_ascii=False, indent=2))
