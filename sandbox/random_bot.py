import json
import random
import sys
message=json.load(sys.stdin)
print(json.dumps({'index':random.randrange(len(message['legal_moves']))}))
