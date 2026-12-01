"""Character 01 material boundaries on the oriented, welded sculpt."""

import heapq

import numpy as np


def isolate_plume(centers, rgb, fa, fb, labels):
    x, y, z = centers.T
    r, g, b = rgb.T
    zone = (z > 1.024) & (z < 1.461) & (y < -.020) & (abs(x) < .173)
    rear = np.interp(z, [1.04, 1.13, 1.18, 1.22, 1.26, 1.36, 1.46],
                     [-.100, -.095, -.100, -.106, -.111, -.105, -.090])
    hair = zone & (y < rear) & (r < .51) & ((r-g > .047) | (y < rear-.012))
    inner = np.interp(z, [1.04,1.16,1.21,1.25,1.29,1.39,1.46],
                      [-.069,-.069,-.084,-.086,-.076,-.063,-.044])
    body = zone & ((y > inner) | (abs(x) > .094) | ((r > .46) & (r-b < .094)))
    valid = zone[fa] & zone[fb]
    aa, bb = fa[valid], fb[valid]
    length = np.linalg.norm(centers[aa] - centers[bb], axis=1)
    diff = np.linalg.norm(rgb[aa] - rgb[bb], axis=1)
    costs = (length * (1 + 6 * diff)).tolist()
    adj = {}
    for face_a, face_b, cost in zip(aa.tolist(), bb.tolist(), costs):
        adj.setdefault(face_a, []).append((face_b,cost))
        adj.setdefault(face_b, []).append((face_a,cost))
    seeds = np.flatnonzero(hair | body)
    distance = np.full(len(z), np.inf)
    distance[seeds] = 0.0
    source = hair.copy()
    heap = [(0., int(i)) for i in seeds]
    heapq.heapify(heap)
    while heap:
        dist, i = heapq.heappop(heap)
        if dist > distance[i]:
            continue
        for j, cost in adj.get(i, ()):
            d = dist + cost
            if d < distance[j]:
                distance[j] = d
                source[j] = source[i]
                heapq.heappush(heap, (d,j))
    known = zone & np.isfinite(distance)
    wrong = known & (~source) & (labels == 1)
    labels[wrong] = 2
    labels[wrong & (z > 1.269) & (r-g > .085) & (r-b > .105)] = 0
    labels[wrong & (z > 1.308) & (r > .39) & (r-g > .080)] = 0
    labels[known & source] = 1
    strands_on_back = ((z > 1.245) & (z < 1.461) & (y < -.042) &
                       (abs(x)<.107) & (r < .49) & (r-g > .030) & (r-b > .013))
    strands_on_back |= ((z > 1.16) & (z <= 1.245) & (y < -.092) &
                        (abs(x)<.082) & (r < .49) & (r-g > .045) & (r-b > .018))
    labels[strands_on_back] = 1


def remove_inner_skirt(centers, labels):
    x, y, z = centers.T
    yc = np.interp(z, [.85,.94,1.0,1.055], [0.,.005,.014,.029])
    heights = [.85,.89,.94,.98,1.00,1.03]
    rx = np.interp(z, heights, [.195,.193,.18,.164,.154,.14])
    ry = np.interp(z, heights, [.119,.118,.111,.106,.102,.095])
    radial = np.hypot(x/rx,(y-yc)/ry)
    labels[(labels==3) & (z<1.025) & (radial<.78)] = -1


def surface_labels(centers, normals, rgb, face_neighbors):
    x, y, z = centers.T
    ax = np.abs(x)
    r, g, b = rgb.T
    warm_skin = (r - b > 0.115) & (r > 0.47) & (r - g > 0.081)
    labels = np.zeros(len(z), dtype=np.int32)

    boot = (z < 0.301) | ((z < 0.349) & ((r - b < 0.085) | (r < 0.32)))
    labels[boot] = 4
    skirt_region = (ax < 0.211) & (z >= 0.837) & (z < 1.108)
    skirt = skirt_region & (~warm_skin) & ((r < 0.46) | (z < 1.032))
    buckle = (z > 1.034) & (z < 1.08) & (ax < 0.035) & (y > 0.099)
    labels[skirt | buckle] = 3
    sleeves = (ax > 0.13) & (z > 0.932) & (z < 1.405)
    top = (z > 1.106) & (z < 1.447)
    labels[(sleeves | top) & (~warm_skin) & (~skirt)] = 2

    # Backward facing plume extends below the bomber jacket, where the dark grey
    # of the shorts and chest is close in value to the umber strands.
    tail_front = np.interp(z, [1.03, 1.09, 1.20, 1.32, 1.41, 1.46],
                           [-0.080, -0.068, -0.054, -0.054, -0.051, -0.034])
    tail = (z > 1.025) & (z < 1.48) & (y < tail_front) & (ax < 0.118) & (r < 0.54)
    skull = (z >= 1.448) & ((r < 0.49) | (y < -0.063) | (z > 1.623))
    face = (y > 0.031) & (ax < 0.056) & (z >= 1.446) & (z <= 1.587)
    labels[(tail | skull) & (~face)] = 1
    # Keep the exposed back skin and metal hoops with the head.
    labels[(z > 1.425) & (z < 1.586) & warm_skin] = 0
    labels[(z < 1.636) & face] = 0

    fa, fb = face_neighbors
    isolate_plume(centers, rgb, fa, fb, labels)
    for _ in range(3):
        votes = np.zeros((len(z), 5), dtype=np.int16)
        votes[np.arange(len(z)), labels] += 1
        np.add.at(votes, (fa, labels[fb]), 1)
        np.add.at(votes, (fb, labels[fa]), 1)
        # Keep the current class on ties at narrow straps and bangs.
        winner = np.argmax(votes, axis=1)
        changed = votes[np.arange(len(z)), winner] > votes[np.arange(len(z)), labels]
        labels[changed] = winner[changed]

    neighbors = [[] for _ in z]
    for a, b in zip(fa.tolist(), fb.tolist()):
        neighbors[a].append(b)
        neighbors[b].append(a)
    seen = np.zeros(len(z), dtype=bool)
    for start in range(len(z)):
        if seen[start]:
            continue
        label = labels[start]
        seen[start] = True
        region = [start]
        border = []
        for face_id in region:
            for other in neighbors[face_id]:
                if labels[other] != label:
                    border.append(labels[other])
                elif not seen[other]:
                    seen[other] = True
                    region.append(other)
        if label == 2 and z[region].min() > 1.235 and y[region].max() < -.028:
            # The jacket is a large connected sleeve/back piece. Small separate
            # chestnut strands on the exposed upper back belong to the plume.
            if np.median(r[region]) < .46 and np.median(r[region]-g[region]) > .029:
                labels[region] = 1
                continue
        if len(region) < 32 and border:
            labels[region] = np.argmax(np.bincount(border, minlength=5))

    # Crop the welded under-skirt infill to horizontal leg openings, formed by
    # the mesh bisect in geometry.py. Keep the exposed thigh geometry below it.
    skirt_bottom = 0.849
    infill = (ax < 0.221) & (z > skirt_bottom + 1e-6) & (z < 0.991) & (labels == 0)
    labels[infill] = -1
    # Inward facing peach/grey caps bridging the original skirt and thighs.
    flat_bridge = skirt_region & (z < 0.919) & (normals[:, 2] < -0.52)
    labels[flat_bridge] = -1
    remove_inner_skirt(centers, labels)
    return labels
