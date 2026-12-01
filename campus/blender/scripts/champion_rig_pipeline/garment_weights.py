"""Fit trousers across the connected inseam using a small set of hip articulation poses."""
import numpy as np


def smooth(a, b, x):
    t = np.clip((x-a)/(b-a), 0, 1)
    return t*t*(3-2*t)


def hip_displacements(points, segments):
    # Generate sagittal and abducted poses about the two measured sockets. Each
    # vertex can only move with the pelvis or with its own side's thigh.
    poses = ((72,-25,4),(-25,72,4),(120,84,11),(84,120,11),(65,65,0),
             (105,-15,5),(-15,105,5),(0,0,22),(22,65,42),(65,22,42),
             (68,15,48),(15,68,48))
    shifts = []
    for left, right, flare in poses:
        moved = np.zeros_like(points)
        for side, angle, sign in (("Left",left,-1),("Right",right,1)):
            flex, spread = np.deg2rad([angle,-sign*flare])
            cf,sf,cs,ss = np.cos(flex),np.sin(flex),np.cos(spread),np.sin(spread)
            rotation = np.array([[cs,ss*sf,ss*cf],[0,cf,-sf],[-ss,cs*sf,cs*cf]])
            mask = points[:,0]*sign>0 if sign<0 else points[:,0]>=0
            offset = points[mask]-segments[side+"UpperLeg"][0]
            moved[mask] = offset @ rotation.T-offset
        shifts.append(moved)
    return np.stack(shifts)


def fit_inseam(pooled, edges, fields, idx, segments, height):
    """Project overly long posed fabric edges back toward their bind lengths.

    The only fitted parameter is the thigh/pelvis mix at each vertex. No opposite
    leg weight or helper bone is introduced. Other garments at a sewn vertex get
    the same fitted value through the common welded field.
    """
    hips = idx["Hips"]
    thighs = [idx["LeftUpperLeg"],idx["RightUpperLeg"]]
    leg = fields[:,thighs].sum(axis=1)
    pivot = .5*(segments["LeftUpperLeg"][0][2]+segments["RightUpperLeg"][0][2])
    eligible = ((fields[:,hips]+leg>.999) &
                (pooled[:,2]>pivot-.149*height) & (pooled[:,2]<pivot+.094*height))
    selected = np.unique(np.sort(edges[eligible[edges].all(axis=1)],axis=1),axis=0)
    ids, inverse = np.unique(selected,return_inverse=True)
    a,b = inverse.reshape(-1,2).T
    p = pooled[ids]
    bind = p[a]-p[b]
    length = np.linalg.norm(bind,axis=1)
    retain = length>1e-5
    a,b,bind,length = a[retain],b[retain],bind[retain],length[retain]
    delta = hip_displacements(p,segments)
    da,db = delta[:,a],delta[:,b]
    initial = leg[ids]
    weight = initial.copy()
    free = smooth(pivot-.143*height,pivot-.099*height,p[:,2])*(1-smooth(pivot+.044*height,pivot+.077*height,p[:,2]))
    columns = np.arange(len(a))
    for _ in range(150):
        edge = bind+da*weight[a][None,:,None]-db*weight[b][None,:,None]
        distance = np.maximum(np.linalg.norm(edge,axis=2),1e-9)
        excess = np.maximum(0,distance-1.25*length)
        pose = excess.argmax(axis=0)
        error = excess[pose,columns]
        direction = edge[pose,columns]/distance[pose,columns,None]
        ga = (direction*da[pose,columns]).sum(axis=1)
        gb = -(direction*db[pose,columns]).sum(axis=1)
        active = error>.0001
        correction = np.where(active,error/(ga*ga*free[a]+gb*gb*free[b]+.001),0)
        step = (np.bincount(a,-correction*ga,len(p))+np.bincount(b,-correction*gb,len(p)))
        count = np.maximum(1,np.bincount(a,active,len(p))+np.bincount(b,active,len(p)))
        weight = np.clip(weight+free*(.64*step/count+.004*(initial-weight)),0,1)
    changed = abs(weight-initial)>1e-6
    selected = ids[changed]
    weight = weight[changed]
    fields[selected] = 0
    fields[selected,hips] = 1-weight
    fields[selected,np.where(pooled[selected,0]<0,thighs[0],thighs[1])] = weight
    return int(changed.sum())
