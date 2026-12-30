"""Original elliptic two-body element/state conversion in SI, radians."""
import math

def eccentric_anomaly(mean,e):
    E=(mean+math.pi)%math.tau-math.pi
    for _ in range(20):
        change=(E-e*math.sin(E)-((mean+math.pi)%math.tau-math.pi))/(1-e*math.cos(E));E-=change
        if abs(change)<1e-14:return E
    raise ValueError('Kepler iteration did not converge')

def state_from_basis(a,e,mean,p_hat,q_hat,mu):
    E=eccentric_anomaly(mean,e);c,s=math.cos(E),math.sin(E);root=math.sqrt(1-e*e);n=math.sqrt(mu/a**3)
    r=[a*((c-e)*p_hat[i]+root*s*q_hat[i]) for i in range(3)]
    v=[n*a/(1-e*c)*(-s*p_hat[i]+root*c*q_hat[i]) for i in range(3)]
    return r,v

def basis(inclination,raan,argp=0):
    c,s=math.cos(raan),math.sin(raan);ci,si=math.cos(inclination),math.sin(inclination);cw,sw=math.cos(argp),math.sin(argp)
    return [c*cw-s*sw*ci,s*cw+c*sw*ci,sw*si],[-c*sw-s*cw*ci,-s*sw+c*cw*ci,cw*si]

def quaternion_from_matrix(r):
    trace=sum(r[i][i] for i in range(3))
    if trace>0:
        s=2*math.sqrt(trace+1);q=[(r[2][1]-r[1][2])/s,(r[0][2]-r[2][0])/s,(r[1][0]-r[0][1])/s,s/4]
    else:
        i=max(range(3),key=lambda k:r[k][k]);j=(i+1)%3;k=(i+2)%3;s=2*math.sqrt(1+r[i][i]-r[j][j]-r[k][k])
        q=[0,0,0,(r[k][j]-r[j][k])/s];q[i]=s/4;q[j]=(r[j][i]+r[i][j])/s;q[k]=(r[k][i]+r[i][k])/s
    length=math.hypot(*q);return [v/length for v in q]
