"""Rebuild original, CC0 reaction cards and synthesized sounds. No downloads."""
import json
import math
import struct
import wave
import zlib
from pathlib import Path

ROOT = Path(__file__).parent

def card(name, pattern, color):
    width = height = 160
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            gx, gy = (x-32)//16, (y-24)//16
            ink = 0 <= gy < len(pattern) and 0 <= gx < len(pattern[gy]) and pattern[gy][gx] == '1'
            row.extend((*color, 255) if ink else (15, 23, 42, 230))
        rows.append(b'\0'+row)
    def chunk(kind, data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    (ROOT/name).write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',width,height,8,6,0,0,0))+chunk(b'IDAT',zlib.compress(b''.join(rows)))+chunk(b'IEND',b''))

def sound(name, frequencies):
    rate, duration = 24000, .45
    with wave.open(str(ROOT/name),'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(rate)
        samples = []
        for n in range(int(rate*duration)):
            t=n/rate
            f=frequencies[min(len(frequencies)-1,int(t/duration*len(frequencies)))]
            value=.2*math.sin(2*math.pi*f*t)*min(1,t/.01)*(1-t/duration)**2
            samples.append(struct.pack('<h',int(value*32767)))
        out.writeframes(b''.join(samples))

if __name__ == '__main__':
    sound('reveal.wav',[440,660,880]); sound('oops.wav',[300,220,140])
    (ROOT/'manifest.json').write_text(json.dumps([
        {'id':'reveal','file':'reveal.wav','kind':'sound','context':'short positive reveal','license':'CC0; original synthesized sound'},
        {'id':'oops','file':'oops.wav','kind':'sound','context':'small harmless mistake or failed expectation','license':'CC0; original synthesized sound'},
    ],indent=2)+'\n')
