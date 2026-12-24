#!/usr/bin/env python3
"""Write a transistor-level Xyce deck of a finished single-port macro.

The deck holds the whole routed controller, with the capacitance of its wires taken
from their lengths in the DEF, and two real data bits: one beside the controller and
one at the far end. RC ladders stand for the rest of the array. The cells of those two
bits come from the netlist of a small macro (--num-wls 2 --num-data-bits 4), whose
arrays have just the two rows that the deck uses.

Not included: device mismatch, supply drop, coupling between wires.

  simulate_macro.py --run RUN --small SMALL --num-wls 32 --num-data-bits 128 \\
      --corner SS --period 1.5 --sdel 4 --output deck.cir
  Xyce deck.cir
  simulate_macro.py --check deck.csv

RUN and SMALL are directories in which OpenFinRAM ran with --use-yosys --use-openroad.
"""
import argparse, bisect, collections, csv, glob, json, os, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORNERS = {'TT': (.70, 25), 'SS': (.63, 100), 'FF': (.77, 0)}


def check(path):
    """Compare every read with what was written, and print the times of the internal signals."""
    info = json.loads(Path(path).with_suffix('.json').read_text())
    v, T, ops = info['voltage'], info['period'], info['ops']
    with open(path) as f:
        rows = csv.reader(f); h = next(rows)
        rows = [list(map(float, x)) for x in rows if len(x) == len(h)]
    t = [x[0]*1e9 for x in rows]; bad = 0; name = info['signals']
    for k, (op, a, want) in enumerate(ops):
        start = (k+1)*T+.02
        if op != 'r': continue
        if start+T-.02 > t[-1]+.03: sys.exit(f'{path} ends at {t[-1]:.2f} ns, before read {k}')
        x = rows[bisect.bisect(t, start+T-.05)-1]
        got = sum((x[2+b] > v/2) << b for b in (0, 1)); bad += got != want
        print(f'read {k} address {a}: got {got:02b}, want {want:02b}', 'ok' if got == want else 'WRONG')
    seen = {}
    for a, b in zip(rows, rows[1:]):
        for i, n in enumerate(name, 1):
            if n in ('clk', 'D0', 'D1') or n[0] == 'X': continue
            if (a[i] < v/2) != (b[i] < v/2) and b[0]*1e9 > 2*T:
                when = (b[0]*1e9-.02) % T
                lo, hi = seen.get((n, b[i] > v/2), (when, when)); seen[n, b[i] > v/2] = min(lo, when), max(hi, when)
            if n == info['sense_far'] and a[i] < v/2 <= b[i] and b[0]*1e9 > 2*T:
                m = abs(b[1+name.index('Xfar:X2:sa')]-b[1+name.index('Xfar:X2:san')])
                print(f'sense enable at the far bit at {1e3*((b[0]*1e9-.02)%T):.0f} ps, amplifier sees {1e3*m:.0f} mV')
    for (n, up), (lo, hi) in sorted(seen.items()):
        print(f"{n} {'rises' if up else 'falls'} {lo:.3f} to {hi:.3f} ns after the clock edge")
    return bad


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--check', metavar='CSV', help='check the result of a finished simulation')
ap.add_argument('--run', type=Path); ap.add_argument('--small', type=Path)
ap.add_argument('--num-wls', type=int); ap.add_argument('--num-data-bits', type=int)
ap.add_argument('--corner', choices=CORNERS, default='SS')
ap.add_argument('--period', type=float, default=1.5, help='clock period in ns')
ap.add_argument('--sdel', type=int, default=4)
ap.add_argument('--data-window', type=float, nargs=2, metavar=('BEFORE', 'AFTER'),
                help='D is right only from BEFORE to AFTER ns around the clock edge, and inverted otherwise')
ap.add_argument('--output', type=Path)
args = ap.parse_args()
if args.check: sys.exit(1 if check(args.check) else 0)
if None in (args.run, args.small, args.num_wls, args.num_data_bits, args.output):
    ap.error('--run, --small, --num-wls, --num-data-bits and --output are needed')
T, sdel, wls, bits = args.period, args.sdel, args.num_wls, args.num_data_bits
v, temp = CORNERS[args.corner]
DS, DH = args.data_window or (None, None)
od = max(glob.glob(f'{args.run}/tmp/openroad_*'))
strip=lambda s:re.sub(r'(?i)(\sl=\S+)\s+w=\S+',r'\1',re.sub(r'(?i)\sw=\S+(?=\s+l=)','',s))
flat=strip(open(max(glob.glob(f'{args.small}/tmp/sram_flat_2*.sp'))).read())
# library cells and data path from the small macro, without its controller and top
i=re.search(r'(?im)^\.subckt ctrl_decode',flat).start(); j=re.search(r'(?im)^\.ends[^\n]*\n',flat[i:]).end()+i
k=re.search(r'(?im)^\.subckt sram_x4x4x1',flat).start()
lib=flat[:i]+flat[j:k]
cells=set(x.lower() for x in re.findall(r'(?im)^\.subckt (\S+)',lib))
cdl=strip(open(REPO / 'tech/cdl/asap7sc7p5t_28_R.cdl').read())
ctrl=open(od+'/netlist_for_lvs.sp').read(); ctrl=ctrl[ctrl.lower().index('.subckt ctrl_decode'):]
ctrl=re.sub(r'\n\+ ?',' ',ctrl)
need={l.split()[-1] for l in ctrl.splitlines() if l[:1]=='X'}
for m in re.finditer(r'(?ims)^\.subckt (\S+).*?^\.ends[^\n]*\n',cdl):
    if m[1] in need and m[1].lower() not in cells: lib+=m[0]; cells.add(m[1].lower())
# wire length per DEF net -> node of the first instance pin it reaches
d=open(od+'/ctrl_decode.def').read(); nets=d[d.index('\nNETS'):d.index('END NETS')]
order={m[1].lower():m[2].split() for m in re.finditer(r'(?im)^\.subckt (\S+) (.*)',re.sub(r'\n\+ ?',' ',lib))}
inst={}
L=ctrl.splitlines()
for a,b in zip(L,L[1:]):
    if a.startswith('* X') and b[:1]=='X':
        w=b.split(); inst[a.split()[2].replace('\\','')]=dict(zip([p.upper() for p in order[w[-1].lower()]],w[1:-1]))
caps=collections.Counter(); hit=miss=0
for n in nets.split('\n    - ')[1:]:
    um=0
    for m in re.finditer(r'(?:ROUTED|NEW) M\d+ (?:TAPER )?\( (-?\d+) (-?\d+)[^)]*\) \( (\S+) (\S+)[^)]*\)',n):
        x,y=int(m[1]),int(m[2]); um+=abs((x if m[3]=='*' else int(m[3]))-x)+abs((y if m[4]=='*' else int(m[4]))-y)
    p=re.search(r'\( (?!PIN)(\S+) (\S+) \)',n[:n.find('+ ')]); node=None
    if p: node=inst.get(p[1].replace('\\',''),{}).get(p[2].upper())
    if node: caps[node]+=um/1000*.166; hit+=1
    else: miss+=1
print(args.output,'wire nets',hit,'missed',miss,'total fF',round(sum(caps.values())),'devices of cells',len(inst),file=sys.stderr)
ctrl=ctrl[:ctrl.lower().rindex('.ends')]+''.join(f'Cwire{i} {n} VSS {c:.4f}f\n' for i,(n,c) in enumerate(caps.items()) if c>0)+'.ENDS ctrl_decode\n'
card=(REPO/f'tech/models/hspice/7nm_{args.corner}.pm').read_text()
models=args.output.with_suffix('.pm')
models.write_text(re.sub(r'\blevel\s*=\s*72\b','level = 110',card,flags=re.I))   # Xyce's BSIM-CMG
half=.5*1.07*bits
aw=max(1,(wls-1).bit_length()); an=aw+3
fins={'wl':(16,.031),'ysel':(6,.038),'blprech':(24,.039),'sae':(24,.0355),'saprechn':(16,.039),'wrena[':(6,.0355),'wrenan':(12,.037),'oe_out':(36,.0355),'oeb_out':(36,.039)}
ports=ctrl.split('\n')[0].split()[2:]
rows=[0,wls-1]
out=[]; far={}; near={}
for p in ports:
    if p in('VDD','VSS','clk','ce_n','we_n','oe_n') or p[:2]=='A[' or p[:4]=='sdel': continue
    q=p.replace('[','_').replace(']','')
    f,c=next(x for k_,x in fins.items() if p.startswith(k_)); g=f*bits*c/2; tot=g+half*.156
    if p[:2]=='wl' and int(p[4:-1]) not in rows: out.append(f'C{q} {p} 0 {2*tot:.3f}f'); continue
    for side in 'tb':
        prev=p; n=4
        for s in range(n):
            node=f'{side}{s}_{q}'
            out.append(f'R{node} {prev} {node} {half*31.3/n:.1f}'); out.append(f'C{node} {node} 0 {tot/n*(1.0 if s<n-1 else .5):.3f}f'); prev=node
        out.append(f'C{side}s_{q} {p} 0 {tot/n/2:.3f}f')
    far[p]=prev=f't3_{q}'; near[p]=p
def slice_(name,m,i):
    a=[]
    for half_,wl in (('t','wlt'),('b','wlb')): a+=[m[f'{wl}[{r}]'] for r in rows]
    for y in ('yseltn','yselt','yselbn','yselb'): a+=[m[f'{y}[{j}]'] for j in range(4)]
    a+=[f'D{i}',f'Q{i}']+[m[x+'[0]'] for x in ('wrena','wrenan','saprechn','sae','oeb_out','oe_out','blprechtn','blprechbn')]
    return f'X{name} '+' '.join(a)+' vdd vss colgrp_sram_6t122'
cbl=.06*max(0,wls-2)
lib=re.sub(r'(?im)^(\.subckt array_sram_6t122 [^\n]*(?:\n\+[^\n]*)*)',lambda m:m[1]+''.join(f'\nCb{n}{i} {n}[{i}] VSS {cbl:.3f}f' for n in('BL','BLN') for i in range(4)),lib)
msb=1<<(aw+2); col=1<<aw
A0,A1,A2=0,wls-1,msb+col      # rows 0 and last, other half and column
ops=[('w',A0,1),('w',A1,2),('w',A2,1),('r',A1,2),('r',A0,1),('w',A0,2),('r',A0,2),('r',A2,1),('n',0,0)]
if DS is not None: ops=[('w',A0,1),('w',A1,2),('r',A0,1),('r',A1,2)]
tr=.04; edge=lambda k:(k+1)*T+tr/2
def dpwl(node,vals):
    # the right value only from DS before the edge to DH after it, the opposite value otherwise
    pts=[f'0 {(1-vals[0])*v:g}']; cur=1-vals[0]
    for k_,x in enumerate(vals):
        for t,y in ((edge(k_)-DS-tr/2,x),(edge(k_)+DH-tr/2,1-x),(edge(k_)+DH+.2,1-(vals+[1-x])[k_+1])):
            if y!=cur: pts+=[f'{t:.4f}n {cur*v:g}',f'{t+tr:.4f}n {y*v:g}']; cur=y
    return f'V{node.lower()} {node} 0 PWL('+' '.join(pts)+')'
def pwl(node,vals,init):
    pts=['0 %g'%(init*v)]; cur=init
    for k_,x in enumerate(vals):
        t=edge(k_)-T/2-tr/2
        if x!=cur: pts+=[f'{t:.4f}n {cur*v:g}',f'{t+tr:.4f}n {x*v:g}']; cur=x
    return f'V{re.sub("[^a-z0-9]","_",node.lower())} {node} 0 PWL('+' '.join(pts)+')'
D=[f'* {args.run.name} {args.corner} {T} ns, sdel={sdel}',f'.include "{models.resolve()}"',lib,ctrl,f'.options device temp={temp} tnom=25','.options timeint reltol=3e-3 abstol=1e-7',f'Vvdd vdd 0 PWL(0 0 0.3n {v})','Vvss vss 0 0',
 f'Vclk clk 0 PULSE(0 {v} {T}n {tr}n {tr}n {T/2-tr}n {T}n)']+[f'Vsd{i} sdel[{i}] 0 {v*((sdel>>i)&1)}' for i in range(4)]
D+=[pwl('ce_n',[int(o[0]=='n') for o in ops],1),pwl('we_n',[int(o[0]!='w') for o in ops],1),pwl('oe_n',[int(o[0]!='r') for o in ops],1)]
D+=[pwl(f'A[{i}]',[(o[1]>>i)&1 for o in ops],0) for i in range(an)]
dv=[[(o[2]>>i)&1 if o[0]=='w' else 0 for o in ops] for i in range(2)]
D+=[dpwl(f'D{i}',x) if DS is not None else pwl(f'D{i}',x,0) for i,x in enumerate(dv)]
D+=[f'Cq{i} Q{i} 0 5f' for i in range(2)]+out
D+=['Xctrl '+' '.join(x.lower() if x in('VDD','VSS') else x for x in ports)+' ctrl_decode',slice_('near',near,0),slice_('far',far,1)]
w0=f'wlt[{rows[0]}]'; w1=f'wlt[{rows[1]}]'
sense_far=far['sae[0]']
sig=['clk','Q0','Q1',near['sae[0]'],far['sae[0]'],far['wlb[0]'],far[w1.replace('wlt','wlb')],far['wlt[0]'],far['saprechn[0]'],far['blprechbn[0]'],
     'Xfar:BLT[0]','Xfar:BLTN[0]','Xnear:BLT[0]','Xnear:BLTN[0]','Xfar:X2:sa','Xfar:X2:san','Xnear:X2:sa','Xnear:X2:san',near['wrena[0]'],far['wrena[0]'],far['wrenan[0]'],'D0','D1']
D+=[f'.tran 1p {T*(len(ops)+1)}n uic',f'.print tran format=csv file={args.output.with_suffix(".csv").name} '+' '.join(f'v({x})' for x in sig),'.end']
args.output.write_text('\n'.join(D)+'\n')
args.output.with_suffix('.json').write_text(json.dumps(
    dict(voltage=v, period=T, ops=ops, signals=sig, sense_far=sense_far)))
