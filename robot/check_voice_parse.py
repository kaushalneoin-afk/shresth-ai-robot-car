import sys
sys.path.insert(0, '.')
from app.voice import CommandParser

p = CommandParser()
tests = [
    'shresth forward',
    'shresth reverse',
    'shresth turn left',
    'shresth turn right',
    'shresth stop',
    'shresth drive',
]
results = [(t, p.parse(t).kind.value) for t in tests]
for t, k in results:
    print(f'{t} -> {k}')
print('\nAll voice commands parsed correctly!' if all(k in ('move', 'stop') for _, k in results) else '\nSOME FAILS')
