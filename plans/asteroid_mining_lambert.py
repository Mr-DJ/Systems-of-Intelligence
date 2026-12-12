"""Lambert window scan used for plans/asteroid_mining.md (research tool, not part of the live system).
Frame check: catalog state_vector = (x, z, -y) of the standard Kepler rotation; Earth = standard J2000 elements with t=0 at tick 0
(reproduces the catalog Earth position at tick 643 to <0.1 deg). Run: python3 plans/asteroid_mining_lambert.py
"""
import json, math
c=json.load(open(__import__('os').path.join(__import__('os').path.dirname(__file__),'..','spacerace-docs','catalog.json')))
AU=149597870.7; T0=c['tick']
def kep(oe, tick):
    a=oe['a']*AU; e=oe['e']
    M=math.radians(oe['mean_anomaly_0_deg'])+2*math.pi*tick*8.64/oe['period_hours']
    E=M
    for _ in range(50): E-= (E-e*math.sin(E)-M)/(1-e*math.cos(E))
    xp=a*(math.cos(E)-e); yp=a*math.sqrt(1-e*e)*math.sin(E)
    i,O,w=(math.radians(oe[k]) for k in ('inc_deg','lon_asc_node_deg','arg_periapsis_deg'))
    cO,sO,cw,sw,ci,si=math.cos(O),math.sin(O),math.cos(w),math.sin(w),math.cos(i),math.sin(i)
    x=(cO*cw-sO*sw*ci)*xp+(-cO*sw-sO*cw*ci)*yp
    y=(sO*cw+cO*sw*ci)*xp+(-sO*sw+cO*cw*ci)*yp
    z=(sw*si)*xp+(cw*si)*yp
    return (x,y,z)
MU=1.32712440018e11; MUE=398600.4418
EARTH={'a':1.00000261,'e':0.01671123,'inc_deg':0.0,'lon_asc_node_deg':0.0,'arg_periapsis_deg':102.93768,'mean_anomaly_0_deg':100.46457-102.93768,'period_hours':8766.0}
nodes={n['id']:n for n in c['nodes']}
def pos(oe,tick): return kep(oe,tick)
def vel(oe,tick,h=0.01):
    p1=kep(oe,tick-h); p2=kep(oe,tick+h); return [(b-a)/(2*h*8.64*3600) for a,b in zip(p1,p2)]
def stumpC(z):
    if z>1e-8: return (1-math.cos(math.sqrt(z)))/z
    if z<-1e-8: return (math.cosh(math.sqrt(-z))-1)/(-z)
    return 0.5
def stumpS(z):
    if z>1e-8: s=math.sqrt(z); return (s-math.sin(s))/s**3
    if z<-1e-8: s=math.sqrt(-z); return (math.sinh(s)-s)/s**3
    return 1/6
def norm(v): return math.sqrt(sum(x*x for x in v))
def cross(a,b): return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
def lambert(r1,r2,tof,prograde=True):
    R1,R2=norm(r1),norm(r2)
    cd=sum(a*b for a,b in zip(r1,r2))/(R1*R2); cd=max(-1,min(1,cd))
    dth=math.acos(cd)
    if (cross(r1,r2)[2]<0)==prograde: dth=2*math.pi-dth
    A=math.sin(dth)*math.sqrt(R1*R2/(1-math.cos(dth)))
    def y(z): return R1+R2+A*(z*stumpS(z)-1)/math.sqrt(stumpC(z))
    def F(z):
        yy=y(z)
        if yy<0: return None
        return (yy/stumpC(z))**1.5*stumpS(z)+A*math.sqrt(yy)-math.sqrt(MU)*tof
    # bisection on z in [-4pi^2, 4pi^2)
    lo,hi=-4*math.pi**2+1e-6, 4*math.pi**2-1e-6
    # find lo where y>=0
    z=lo
    while y(lo)<0: lo+=0.1
    flo=F(lo); fhi=F(hi)
    if flo is None or fhi is None or flo*fhi>0: return None
    for _ in range(200):
        m=(lo+hi)/2; fm=F(m)
        if fm is None: lo=m; continue
        if fm*flo>0: lo,flo=m,fm
        else: hi=m
    z=(lo+hi)/2; yy=y(z)
    f=1-yy/R1; g=A*math.sqrt(yy/MU); gd=1-yy/R2
    v1=[(b-f*a)/g for a,b in zip(r1,r2)]; v2=[(gd*b-a)/g for a,b in zip(r1,r2)]
    return v1,v2
def leg(dep_oe,arr_oe,t0,tof_ticks):
    r1=pos(dep_oe,t0); r2=pos(arr_oe,t0+tof_ticks); tof=tof_ticks*8.64*3600
    best=None
    for pg in (True,):
        s=lambert(r1,r2,tof,pg)
        if not s: continue
        v1,v2=s
        vi1=norm([a-b for a,b in zip(v1,vel(dep_oe,t0))]); vi2=norm([a-b for a,b in zip(v2,vel(arr_oe,t0+tof_ticks))])
        best=(vi1,vi2)
    return best
def oberth(vinf,r=6778.0):
    vc=math.sqrt(MUE/r); return math.sqrt(vinf**2+2*MUE/r)-vc

if __name__ == "__main__":
    for t in ("nea_kamooalewa", "nea_bennu"):
        oe = nodes[t]["orbital_elements"]
        for t0, tof in ((2450, 740), (1800, 1200), (3460, 740)):
            r = leg(EARTH, oe, t0, tof)
            if r: print(t, t0, tof, "tof_hours", tof * 8.64, "dvLEO %.2f match %.2f" % (oberth(r[0]), r[1]))
