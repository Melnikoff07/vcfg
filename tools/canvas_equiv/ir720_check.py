"""720p variant IR = original IR + the store wrapper only (names canonicalised)."""
import re,sys
from pathlib import Path
d=Path(sys.argv[1])/'ir'
def canon(lines):
    names={}
    def sub(m):
        k=m.group(0)
        if k not in names: names[k]=f'%{m.group(1)}#{len(names)}'
        return names[k]
    return [re.sub(r'%([vd])\d+',sub,l) for l in lines]
ok=True
for name in ('screen_gather','gmv_gather','pc_out'):
    a=(d/f'{name}.ll').read_text().splitlines()
    b=(d/f'{name}_720.ll').read_text().splitlines()
    out=[];i=0;wr=0
    while i<len(b):
        l=b[i]
        m=re.match(r'  br i1 (%v\d+),label %m720s(\d+),label %m720e\2$',l)
        if m:
            # the 9 value lines before: urem x, icmp, urem y, icmp, and, udiv x, sub x, udiv y, sub y
            vals=out[-9:]; del out[-9:]
            assert 'urem i32' in vals[0] and 'urem i32' in vals[2] and 'and i1' in vals[4] and 'udiv' in vals[5] and 'udiv' in vals[7],vals
            x=re.search(r'urem i32 (%\w+),3',vals[0]).group(1); y=re.search(r'urem i32 (%\w+),3',vals[2]).group(1)
            X=re.match(r'  (%v\d+) = sub',vals[6]).group(1); Y=re.match(r'  (%v\d+) = sub',vals[8]).group(1)
            st=b[i+2]; assert b[i+1]==f'm720s{m.group(2)}:' and b[i+3]==f'  br label %m720e{m.group(2)}' and b[i+4]==f'm720e{m.group(2)}:'
            out.append(st.replace(f'i32 {X},i32 {Y}',f'i32 {x},i32 {y}'))
            i+=5; wr+=1; continue
        out.append(l); i+=1
    same=canon(out)==canon(a)
    print(name,'wrappers',wr,'rest identical',same)
    ok&=same and wr==2
sys.exit(0 if ok else 1)
