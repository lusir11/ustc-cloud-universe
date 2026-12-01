"""Measure garment transitions and label the oriented welded source before splitting it."""
from collections import defaultdict
import numpy as np


def garment_fit(centers, rgb, profile):
    x, y, z = centers.T
    h = profile.height
    ax = np.abs(x)
    # Median atlas color along both legs finds the first persistent shoe/shaft
    # transition. A high boot keeps a matching dark leather shaft above the calf.
    zs = np.arange(.045, .485, .003) * h
    colors = np.array([np.median(rgb[np.abs(z - k) < .007*h], axis=0) for k in zs])
    shoe = np.median(colors[:8], axis=0)
    distance = np.linalg.norm(colors-shoe, axis=1)
    crossing = np.flatnonzero(np.convolve(distance > .09, np.ones(4), 'valid') == 4)
    shoe_top = zs[crossing[0]] if len(crossing) else zs[np.argmax(
        np.linalg.norm(colors[5:]-colors[:-5], axis=1))+2]
    if profile.has_skirt:
        # A dark Mary Jane and a dark stocking may have almost equal median
        # colors. Locate the textured ankle strap above the shoe and the smooth,
        # uniform fabric immediately above it, across both legs.
        ankle = np.flatnonzero((zs > .074*h) & (zs < .117*h))
        contrast = np.array([np.ptp(np.quantile(rgb[np.abs(z-zs[i]) < .005*h, 0], [.2, .8])) for i in ankle])
        contrast_above = np.ptp(np.quantile(rgb[(z > .13*h) & (z < .15*h), 0], [.2, .8]))
        straps = np.flatnonzero(contrast > max(.068, contrast_above*2.6))
        if len(straps) >= 2:
            shoe_top = zs[ankle[straps[-1]]]+.003*h
    if not profile.has_skirt:
        # Trousers and leather can both be black. The cuff still has a color or
        # radius step where the trouser leg ends around the shaft.
        search = (zs > .060*h) & (zs < .17*h)
        scores = np.linalg.norm(np.roll(colors, -3, axis=0)-np.roll(colors, 3, axis=0), axis=1)
        shoe_top = zs[np.argmax(np.where(search, scores, -1))]
    # The neckline is the constriction between the shoulders and jaw.
    necks = np.linspace(.828*h, .903*h, 30)
    # Equal-area bins keep deliberately dense eyes/lips from shifting this
    # estimate upward from the actual neck into the middle of the face.
    neck_width = []
    grid = .0016*h
    for v in necks:
        band = (abs(z-v) < .006*h) & (ax < .125*h)
        section = np.unique(np.rint(centers[band, :2] / grid).astype(np.int32), axis=0)
        neck_width.append(np.quantile(abs(section[:, 0]), .85)*grid)
    neck = necks[np.argmin(neck_width)]
    zs = np.arange(.548, .707, .003) * h
    # The waistband is visible at the front even on characters with long back hair.
    bands = [(np.abs(z-v) < .005*h) & (ax < .068*h) &
             (y > np.quantile(y[(np.abs(z-v) < .009*h) & (ax < .08*h)], .55)) for v in zs]
    cols = np.array([np.median(rgb[band], axis=0) for band in bands])
    step = np.linalg.norm(np.roll(cols, -3, axis=0)-np.roll(cols, 3, axis=0), axis=1)
    valid = (zs > .588*h) & (zs < .654*h)
    chosen = np.argmax(np.where(valid, step, -1))
    # A high-waisted garment can meet a light blouse above the usual belt range.
    # Extend the measured waist only for a distinct dark-to-light textile boundary.
    high = np.argmax(np.where((zs>=.654*h)&(zs<.692*h),step,-1))
    raised = (profile.has_skirt and step[high] > max(.25,1.5*step[chosen]) and
              np.mean(cols[high+3]-cols[high-3])>.15)
    waist = zs[high if raised else chosen]
    fit = dict(boot_top=float(shoe_top), neck=float(neck), waist=float(waist))
    if raised:
        fit["high_contrast_waist"] = True
    if profile.has_skirt:
        # Locate the textile/skin transition where a broad, continuous outer
        # silhouette first encloses both legs. Use the nearest thigh band below it.
        zs = np.arange(.430, .584, .002)*h
        bands = [(np.abs(z-v) < .0035*h) & (ax < .135*h) for v in zs]
        width = np.array([np.quantile(ax[b], .97) for b in bands])
        skin = np.array([np.mean(rgb[b, 0] > .56) for b in bands])
        delta = np.convolve(skin, [.25, .25, .25, .25], mode='same')
        # Bare thighs distinguish the hem from a lower sock or boot cuff.
        peak = np.argmax(np.where((zs > .462*h) & (zs < .565*h),
                                  np.maximum(0, np.roll(delta, 4)-np.roll(delta, -3)) *
                                  (1+np.clip((np.roll(width, -3)-np.roll(width, 4))/(.02*h), 0, 2)), 0))
        hem = float(zs[peak])
        cut = float(hem-.016*h)
        fit.update(hem=hem, cut=cut)
    return fit


def adjacency_cleanup(labels, neighbors, min_region):
    fa, fb = neighbors
    for _ in range(2):
        vote = np.zeros((len(labels), 5), np.int16)
        np.add.at(vote, (fa, labels[fb]), 1)
        np.add.at(vote, (fb, labels[fa]), 1)
        best = vote.argmax(1)
        m = vote[np.arange(len(labels)), best] > np.maximum(1, vote[np.arange(len(labels)), labels]+1)
        labels[m] = best[m]
    graph = defaultdict(list)
    for i, j in zip(fa.tolist(), fb.tolist()):
        graph[i].append(j)
        graph[j].append(i)
    seen = np.zeros(len(labels), bool)
    for i in range(len(labels)):
        if seen[i]:
            continue
        cluster = [i]
        seen[i] = True
        border = []
        for idx in cluster:
            for j in graph[idx]:
                if labels[j] != labels[i]:
                    border.append(labels[j])
                elif not seen[j]:
                    cluster.append(j)
                    seen[j] = True
        if len(cluster) < min_region and border:
            labels[cluster] = np.bincount(border, minlength=5).argmax()
    return labels


def detach_free_hair_tips(strand, centers, neighbors, profile, fit, flank):
    """At the waist, a free hair tip and skirt have disjoint surface connectivity."""
    x, y, z = centers.T
    h = profile.height
    top = fit['waist'] + .05*h
    floor = fit['hem'] + .012*h
    band = (z < top) & (z > floor) & (abs(x) < .132*h)
    a, b = neighbors
    inside = band[a] & band[b]
    graph = defaultdict(list)
    for i, j in zip(a[inside].tolist(), b[inside].tolist()):
        graph[i].append(j)
        graph[j].append(i)
    seen = set()
    for start in graph:
        if start in seen:
            continue
        component = [start]
        seen.add(start)
        for i in component:
            for j in graph[i]:
                if j not in seen:
                    component.append(j)
                    seen.add(j)
        indices = np.asarray(component, dtype=np.int32)
        if z[indices].min() < floor + .024*h:
            # This surface is physically continuous to the skirt hem. Picking
            # isolated dark waistband triangles would send them with the hair.
            strand[indices] = False
        elif (np.mean(strand[indices]) > .32
              and np.median(y[indices] - flank[indices]) < -.012*h):
            # Once a lock is separated in this slab, retain its interior-facing
            # triangles together with its rear highlights and dark strands.
            strand[indices] = True


def recover_fused_hair_ends(strand, c, rgb, neighbors, flank, fit, h):
    """Follow a pigmented hair shaft through its fused contact with a contrasting blouse."""
    x,y,z = c.T
    waist = fit["waist"]
    ax = abs(x)
    behind = y < flank+.008*h
    above = (z>waist+.055*h)&(z<waist+.13*h)&(ax<.040*h)&behind&strand
    skirt = (z>waist-.09*h)&(z<waist-.025*h)&(ax>.048*h)&(ax<.079*h)&behind
    if above.sum()<8 or skirt.sum()<8:
        return
    # The rear skirt and the hair can be equally dark. Their relative R/G/B
    # proportions separate ink-black textile from the warm hair pigmentation.
    chroma = rgb / np.maximum(rgb.sum(1,keepdims=True),.01)
    hair_color = np.median(chroma[above],axis=0)
    cloth_color = np.median(chroma[skirt],axis=0)
    sep = hair_color-cloth_color
    if np.linalg.norm(sep)<.025:
        return
    affinity = ((chroma-cloth_color)@sep)/np.dot(sep,sep)
    threshold = np.quantile(rgb[above].max(1),.96)+.075
    # Include the inner-facing half of a thick shaft. It can lie centimetres
    # in front of its own back silhouette but remains dark against the blouse.
    slab = (ax<.104*h)&(z>waist-.096*h)&(z<waist+.140*h)&(y<flank+.050*h)
    candidate = slab&(rgb.max(1)<threshold)&((affinity>.20)|(z>waist+.010*h))
    a,b = neighbors
    connected = candidate[a]&candidate[b]
    a,b = a[connected],b[connected]
    reached = candidate&above
    while True:
        growth = np.r_[b[reached[a]&~reached[b]], a[reached[b]&~reached[a]]]
        if not len(growth):
            break
        reached[growth] = True
    strand |= reached


def surface_labels(c, n, rgb, neighbors, profile, fit):
    x, y, z = c.T
    ax = np.abs(x)
    h = profile.height
    r, g, b = rgb.T
    skin = (r > .44) & (r-g > .060) & (r-b > .079)
    labels = np.full(len(z), 2, np.int32)
    # Use each hand's actual distal skin cloud, including shaded nails and
    # inter-digital valleys that cannot be classified reliably by color alone.
    labels[skin] = 0
    for sign in (-1, 1):
        zone = (sign*x > .155*h) & (z < .82*h) & (z > .38*h)
        p = np.column_stack([sign*x, z])
        origin = np.mean(p[zone], axis=0)
        _, _, vectors = np.linalg.svd(p[zone]-origin, full_matrices=False)
        axis = vectors[0]*np.sign(vectors[0, 0])
        distance = (p-origin)@axis
        ts = np.linspace(distance[zone].min(), distance[zone].max(), 50)
        bands = [zone & (abs(distance-t) < .010*h) for t in ts]
        fractions = np.array([np.mean(skin[band]) if np.any(band) else 0 for band in bands])
        cloth = np.flatnonzero((fractions < .48) & (ts < ts[-1]-.023*h))
        if len(cloth):
            cuff = ts[cloth[-1]]
            labels[zone & (distance < cuff-.012*h) & (np.interp(distance, ts, fractions) < .33)] = 2
            labels[zone & (distance > cuff+.012*h)] = 0
    labels[z < fit['boot_top']] = 4
    # Follow the skirt or trouser outline at the waist. Arms and cuffs
    # are disconnected outer columns at these heights.
    mid = ax < np.interp(z, [.50*h, .57*h, fit['waist']], [.125*h, .109*h, .103*h])
    trouser = (z >= fit['boot_top']) & (z <= fit['waist']) & mid
    if profile.has_skirt:
        # Keep socks and bare thighs as leg skin on the skeleton.
        labels[trouser] = 0
        skirt = mid & (z > fit['hem']-.031*h) & (z < fit['waist'])
        labels[skirt & (~skin)] = 3
        # The upper band can expose skin above a scalloped or slanted belt.
        # Preserve its measured albedo, especially around an uncovered midriff.
        labels[mid & (z > fit['hem']+.033*h) & (z < fit['waist']-.030*h)] = 3
    else:
        labels[trouser] = 3
    # Locate the posterior hair color in its actual atlas, then use its
    # chromaticity and the local torso silhouette to follow longer locks.
    crown = (z > .949*h) & (ax < .061*h)
    hair_rgb = np.median(rgb[crown & (r <= np.quantile(r[crown], .64))], axis=0)
    neck = fit['neck']
    on_head = (z > neck-.004*h) & (ax < .086*h)
    head_front = on_head & (y > np.quantile(y[on_head], .54)) & (ax < .032*h) & (z < .948*h)
    labels[on_head] = 0
    match = (r < hair_rgb[0]+.18) & (abs((r-g)-(hair_rgb[0]-hair_rgb[1])) < .048)
    labels[on_head & (match | (z > .968*h)) & ~head_front & ~skin] = 1
    if not profile.is_male:
        # A broad head-to-waist search covers both flowing hair and a tied plume.
        # The rear silhouette is measured at each height, independently of scene Y.
        levels = np.linspace(.55*h, neck+.035*h, 36)
        rear = []
        for v in levels:
            shoulder = (abs(z-v) < .010*h) & (ax < .082*h)
            rear.append(np.quantile(y[shoulder], .08))
        back = np.interp(z, levels, rear)
        zone = (z > fit['waist']-.038*h) & (z < neck+.045*h) & (ax < .099*h)
        chroma = (r-g) > (hair_rgb[0]-hair_rgb[1])*.65
        strand = zone & match & ~skin & (chroma | (y < back+.004*h)) & (y < back+.036*h)
        # Locks hanging in front of tailored shoulders have the crown's
        # pigmentation and join the head along the lateral silhouette.
        side = zone & (ax > .029*h) & (ax < .093*h) & (z > neck-.175*h) & (y > back+.035*h)
        close = np.linalg.norm(rgb-hair_rgb, axis=1) < .072
        strand |= side & close & ((r-g) > max(.024, float(hair_rgb[0]-hair_rgb[1])*.77))
        if profile.has_ponytail:
            plume = zone & (ax < .047*h) & (y < back+.024*h) & (r < .44)
            strand |= plume
        # At waist level the skirt can be almost the crown's color. A
        # suspended lock projects behind the back at the same height as the
        # adjacent fabric, whereas a horizontal band belongs to the garment.
        lateral = []
        for v in levels:
            neighbors_at_z = (abs(z-v) < .010*h) & (ax > .053*h) & (ax < .089*h)
            lateral.append(np.quantile(y[neighbors_at_z], .12)
                           if neighbors_at_z.any() else back[np.argmin(abs(z-v))])
        flank = np.interp(z, levels, lateral)
        strand &= (z > fit['waist']+.013*h) | (y < flank-.010*h)
        detach_free_hair_tips(strand, c, neighbors, profile, fit, flank)
        if fit.get("high_contrast_waist"):
            recover_fused_hair_ends(strand,c,rgb,neighbors,flank,fit,h)
        labels[strand] = 1
    labels = adjacency_cleanup(labels, neighbors, 22)
    # Sleeve tips can cross the waist bounding box in a loose A-pose.
    # Keep garment islands within the fitted central clothing envelope.
    labels[(labels == 3) & ~mid] = 2
    if profile.has_skirt:
        cut, hem = fit['cut'], fit['hem']
        # Keep exact cut-plane vertices in body faces below the ring. Remove
        # fused infill and downward-facing bridging faces behind the outer hem.
        labels[mid & (z > cut) & (z < hem+.075*h) & (labels == 0)] = -1
        band = mid & (z > cut-.000002) & (z < hem+.041*h)
        labels[band & (n[:, 2] < -.65) & (labels == 3)] = -1
        labels[mid & (z <= cut) & (z > cut-.030*h)] = 0
    return labels
