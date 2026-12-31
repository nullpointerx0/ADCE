"""F5 live: replay one query shape at one instant. python demo/panels/live_replay.py LINEAGE_UUID EPOCH PURPOSE CATEGORY

Prints the replay verdict (src/adce/api/replay.py) as JSON. The page server passes only values it has validated.
"""

import json
import sys

from adce.api import replay

if __name__ == "__main__":
    lineage, at, purpose, category = sys.argv[1:5]
    print(json.dumps(replay.replay(lineage, purpose, category, int(at)), default=str))
