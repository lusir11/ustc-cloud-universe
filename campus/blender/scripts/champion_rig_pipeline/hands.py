"""Triangle cross sections of the hand in its measured wrist-to-fingers frame."""
import numpy as np


DIGITS = ("Thumb", "Index", "Middle", "Ring", "Little")


def unit(v):
    return v / np.linalg.norm(v)


def section_loops(triangles, depths, station):
    """Intersect each triangle, then join intersection segments across UV chart splits."""
    cut = (depths.min(axis=1) < station) & (depths.max(axis=1) >= station)
    tri, depth = triangles[cut], depths[cut] - station
    if len(tri) == 0:
        return []
    # Within each crossed triangle, one vertex lies on one side and two on the other.
    positive = depth >= 0
    alone = np.where((positive.sum(axis=1) == 1)[:, None], positive, ~positive)
    i = alone.argmax(axis=1)
    row = np.arange(len(tri))
    endpoints = []
    for j in ((i + 1) % 3, (i + 2) % 3):
        fraction = depth[row, i] / (depth[row, i] - depth[row, j])
        endpoints.append(tri[row, i] + fraction[:, None] * (tri[row, j] - tri[row, i]))
    segments = np.stack(endpoints, axis=1)
    keys, ids = np.unique(np.round(segments.reshape(-1, 3), 6), axis=0, return_inverse=True)
    adjacency = [set() for _ in keys]
    for a, b in ids.reshape(-1, 2):
        adjacency[a].add(b)
        adjacency[b].add(a)
    todo = set(range(len(keys)))
    loops = []
    while todo:
        stack = [todo.pop()]
        component = list(stack)
        while stack:
            unseen = adjacency[stack.pop()] & todo
            todo.difference_update(unseen)
            component.extend(unseen)
            stack.extend(unseen)
        if len(component) >= 3:
            loops.append(keys[component])
    return loops


def hand_sections(tri, sign, height):
    lateral = sign * tri[:, :, 0]
    reach = lateral.max()
    tri = tri[(lateral.min(axis=1) > .64 * reach)]
    cloud = tri.reshape(-1, 3)
    low = cloud[:, 2].min()
    centers = []
    for dz in np.array([.030, .045, .060, .075, .090]) * height:
        sl = cloud[np.abs(cloud[:, 2] - low - dz) < .004 * height]
        centers.append(np.percentile(sl, [3, 97], axis=0).mean(axis=0))
    axis = unit(centers[0] - centers[-1])
    axis = unit(np.array([axis[0], axis[1] * .5, axis[2]]))
    depths = (tri - centers[0]) @ axis
    distal = depths.max()
    # Scan from the cuff, through the palm, to the longest fingertip.
    stations = np.arange(-.122, -.0003, .0011) * height + distal
    slices = [section_loops(tri, depths, t) for t in stations]
    return axis, stations, slices


def fit_hand(triangles, sign, height):
    axis, stations, slices = hand_sections(triangles, sign, height)
    # A free finger forms its own closed contour. Track those contours across neighboring
    # planes so a rotated palm or a thumb which ends before the other fingers split works.
    tracks = []
    for j, loops in enumerate(slices):
        if stations[-1] - stations[j] > .074 * height:
            continue
        candidates = []
        for loop in loops:
            size = np.ptp(loop, axis=0)
            if .0012 * height < np.linalg.norm(size) < .020 * height:
                candidates.append((loop.min(axis=0) + loop.max(axis=0)) * .5)
        choices = []
        for n, track in enumerate(tracks):
            gap = j - track[-1][0]
            if gap <= 3:
                for k, p in enumerate(candidates):
                    distance = np.linalg.norm(p - track[-1][1])
                    if distance < height * (.003 + .0014 * gap):
                        choices.append((distance, n, k))
        taken, continued = set(), set()
        for distance, n, k in sorted(choices):
            if n not in continued and k not in taken:
                tracks[n].append((j, candidates[k]))
                taken.add(k)
                continued.add(n)
        tracks.extend([[(j, p)] for k, p in enumerate(candidates) if k not in taken])

    tracks = sorted(tracks, key=len, reverse=True)[:5]
    if len(tracks) != 5 or min(map(len, tracks)) < 7:
        raise ValueError(f"Expected five sustained finger contours on side {sign}, found {[len(t) for t in tracks]}")
    thumb = min(tracks, key=lambda tr: tr[-1][0])
    others = [t for t in tracks if t is not thumb]
    # Establish the transverse direction from the four rays at a common station. The
    # little finger is the short outer ray, including when the hand is rotated palm-down.
    shared = max(t[0][0] for t in others) + 2
    def nearest(tr, j):
        return min(tr, key=lambda pair: abs(pair[0]-j))[1]
    rays = np.stack([nearest(t, shared) for t in others])
    width = np.linalg.svd(rays - rays.mean(axis=0), full_matrices=False)[2][0]
    others = [others[i] for i in np.argsort(rays @ width)]
    if others[0][-1][0] < others[-1][-1][0]:
        others.reverse()
    lateral = unit(nearest(others[0], shared) - nearest(others[-1], shared))
    wrist_candidates = []
    for j, loops in enumerate(slices):
        if not (.085*height < stations[-1]-stations[j] < .122*height):
            continue
        if not loops:
            continue
        rim = np.vstack(loops)
        rim_center = (rim.max(0)+rim.min(0))*.5
        for loop in loops:
            w = np.ptp(loop @ lateral)
            size = np.linalg.norm(np.ptp(loop,axis=0))
            if .020*height < w < .060*height and .026*height < size < .068*height:
                mid = (loop.min(0) + loop.max(0)) * .5
                score = w + 2*np.linalg.norm(mid-rim_center) + 1.4*abs(stations[-1]-stations[j]-.098*height)
                wrist_candidates.append((score, j, loop))
    if not wrist_candidates:
        raise ValueError(f"No wrist section on side {sign}")
    best = sorted(wrist_candidates, key=lambda c: c[0])[:5]
    wrist_j = int(np.median([j for _,j,_ in best]))
    wrist = np.median([(loop.min(0)+loop.max(0))*.5 for _,_,loop in best],axis=0)

    fingers = {}
    report = {}
    for name, track in zip(DIGITS, [thumb, *others]):
        first, last = track[0][0], track[-1][0]
        # The knuckle sits inside the palm, proximal to the visible interdigital web.
        root_j = max(wrist_j+2, first-int(round((.014 if name == "Thumb" else .010)/.0011)))
        root = track[0][1] - axis * (stations[first]-stations[root_j])
        loop = min(slices[root_j], key=lambda l: np.linalg.norm(l-root,axis=1).min())
        # Centre the base across palm thickness using local surfaces at the projected ray.
        local = loop[np.abs((loop-root) @ lateral) < .005*height]
        if len(local) >= 2:
            across = unit(np.cross(axis,lateral))
            root += across * (np.percentile((local-root) @ across,[5,95]).mean())
        span = last - root_j
        fingers[name] = [root, nearest(track, root_j+.45*span),
                         nearest(track,root_j+.75*span), track[-1][1]]
        report[name] = {"individual_sections":len(track), "length_m":float(np.linalg.norm(fingers[name][-1]-root))}
    knuckles = np.mean([fingers[d][0] for d in DIGITS[1:]],axis=0)
    # Anatomical winding keeps the flexion axis continuous when palms turn forward.
    palm = -sign * unit(np.cross(unit(knuckles-wrist), lateral))
    return wrist, knuckles, palm, fingers, report

