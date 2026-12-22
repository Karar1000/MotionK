"""What every exporter needs to know about a spec camera: its lens in millimetres, and its zoom over time."""


def lens_mm(lens):
    """(focal length, sensor width, sensor height, image width px, image height px) of a spec `lens`; lengths in mm.

    A lens given in pixels has no physical size, so a sensor 36 mm wide is assumed. Only ratios reach the picture."""
    lens = lens or {}
    w_px, h_px = (float(x) for x in lens.get('image_px') or lens.get('sensor_mm') or (1920, 1080))
    width = float((lens.get('sensor_mm') or [36.0])[0])
    focal = float(lens['fx']) * width / w_px if 'fx' in lens else float(lens.get('focal_length_mm', width))
    height = focal * h_px / float(lens['fy']) if 'fy' in lens else width * h_px / w_px
    return focal, width, height, w_px, h_px


def zoom_mm(channel, values, lens):
    """The values of a `focal_length` channel in mm."""
    unit = channel.get('unit', 'mm')
    if unit not in ('mm', 'px'):
        raise ValueError(f'{channel.get("id")}: focal_length must be in mm or px, not {unit!r}')
    _, width, _, w_px, _ = lens_mm(lens)
    out = values[:, 0].astype(float) * (width / w_px if unit == 'px' else 1.0)
    if not (out > 0).all():
        raise ValueError(f'{channel.get("id")}: focal_length must be positive')
    return out


def with_ancestors(entities, kinds=('object3d', 'camera')):
    """Names of the entities of these `kinds` and of everything they hang from, in document order.

    Channels are local to the parent, so leaving out a parent (a `group`, say) would move its children."""
    keep = set()
    for name, ent in entities.items():
        if ent.get('kind') in kinds:
            while name in entities and name not in keep:
                keep.add(name)
                name = entities[name].get('parent')
    return [n for n in entities if n in keep]
