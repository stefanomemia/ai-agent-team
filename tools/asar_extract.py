"""Minimal asar reader: list | extract <out_dir> [path-substring-filter]."""
import json, struct, sys, os

def load(path):
    f = open(path, 'rb')
    size_pickle = f.read(16)
    header_size = struct.unpack('<I', size_pickle[12:16])[0]
    header = json.loads(f.read(header_size).rstrip(b'\0').decode('utf-8', 'replace'))
    base = 16 + ((header_size + 3) & ~3)
    return f, header, base

def walk(node, prefix=''):
    for name, ent in node.get('files', {}).items():
        p = prefix + '/' + name
        if 'files' in ent:
            yield from walk(ent, p)
        else:
            yield p, ent

def main():
    path, cmd = sys.argv[1], sys.argv[2]
    f, header, base = load(path)
    if cmd == 'list':
        for p, e in walk(header):
            print(p, e.get('size', 0), 'U' if e.get('unpacked') else '')
    elif cmd == 'extract':
        out, flt = sys.argv[3], (sys.argv[4] if len(sys.argv) > 4 else '')
        for p, e in walk(header):
            if flt not in p or e.get('unpacked') or 'offset' not in e:
                continue
            f.seek(base + int(e['offset']))
            dst = os.path.join(out, p.lstrip('/'))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, 'wb') as o:
                o.write(f.read(e['size']))

main()
