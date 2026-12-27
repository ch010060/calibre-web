"""Offline artwork for creator pages. Coordinates are normalized from top left."""
from io import BytesIO

from PIL import Image, ImageFilter, ImageOps, ImageStat


def cover_score(image, boxes):
    """Favor a distinct subject with room for a crop, contrast and little typography."""
    small = image.resize((90, 120), Image.Resampling.BOX)
    gray = small.convert('L')
    histogram = gray.histogram()
    white = sum(histogram[237:]) / sum(histogram)
    dark = sum(histogram[:20]) / sum(histogram)
    contrast = min(1, ImageStat.Stat(gray).stddev[0] / 60)
    color = min(1, ImageStat.Stat(small.convert('HSV').getchannel(1)).mean[0] / 35)
    lettering = sum(0.03 + 2 * w * h for _, _, w, h in boxes['text'])
    shape = max((1 - abs(w - .75) - abs(h - .74) - abs(x - .5)
                 for x, _, w, h in boxes['rects']), default=0)
    return (contrast + .32 * color + .48 * shape - 1.8 * max(0, white - .25)
            - .65 * dark - lettering)


def crop_center(boxes, span):
    """Choose the least obstructed strip close to the upper part of the subject."""
    if span >= 1:
        return .5
    _, y, _, h = max(boxes['rects'], key=lambda b: b[2] * b[3], default=(.5, .55, 1, 1))
    faces = boxes['faces']
    target = max(span / 2, min(1 - span / 2, y - .15 * h))

    def cost(center):
        penalty = 0
        for _, fy, fw, fh in faces:
            overflow = abs(fy - center) + min(.85 * fh, span / 2) - span / 2
            penalty += max(0, overflow) * min(6, 250 * fw * fh)
        for tx, ty, tw, th in boxes['text']:
            if abs(ty - center) < (span + th) / 2:
                penalty += min(.12, tw * (.17 + th * 3))
        return abs(target - center) + penalty
    return min([target] + [span / 2 + i * (1 - span) / 100 for i in range(101)], key=cost)


def compose(covers, boxes, layout, mobile):
    """Render a full-width B spread or D focal crop with a separate fan of covers."""
    if not 1 <= len(covers) <= 3 or layout not in ('B', 'D'):
        raise ValueError('Expected one to three covers and a B or D layout')
    w, h = (900, 536) if mobile else (1800, 504)
    lead = covers[0]
    background = ImageOps.fit(lead, (90, round(90 * h / w))).filter(ImageFilter.GaussianBlur(5))
    art = background.resize((w, h), Image.Resampling.BICUBIC)
    count = len(covers)
    if layout == 'D':
        left, width = ((0, 1) if mobile else (.31, .69)) if count == 1 else (
            (-.07, .76) if mobile else (.29, .52))
        # Leave the detected faces clear of the foreground stack and its shadow.
        edge = max((x + fw / 2 for x, _, fw, _ in boxes['faces']), default=0)
        if count > 1 and edge:
            width = min(width, ((.46 if mobile else .64) - left) / edge)
        width = round(w * width)
        span = h * lead.width / (width * lead.height)
        center = crop_center(boxes, span)
        anchor = (center - span / 2) / (1 - span) if span < 1 else .5
        cut = ImageOps.fit(lead, (width, h), centering=(.5, anchor))
        mask = Image.new('L', (width, 1))
        mask.putdata([round(255 * min(1, 1 if mobile else i / (.3 * width),
                                      (width - i) / (.2 * width) if count > 1 else 1))
                      for i in range(width)])
        art.paste(cut, (round(left * w), 0), mask.resize(cut.size))

    for i in reversed(range(count if layout == 'B' or count > 1 else 0)):
        image = covers[i]
        offset = i - (count - 1) / 2
        if layout == 'B':
            step = min(.69 * h, w / count) if mobile else .17 * w
            cx = (.5 if mobile else .705) * w + offset * step
            cy = h / 2 - .16 * offset * step
            height = (.88 if count == 1 else 1.08 if mobile else 1.20) * h
            width = min(step * .95, height * image.width / image.height)
            if count == 1:
                width = min(.55 * w if not mobile else .9 * w, height * image.width / image.height)
            angle = 9
        else:
            height = (.56 if mobile else .71) * h
            width = min((.23 if mobile else .14) * w, height * image.width / image.height)
            cx = ((.732 + .116 * offset) if mobile else (.817 + .083 * offset)) * w
            cy = h * (.46 if mobile else .5)
            angle = (7, -6, -14)[i]
        card = ImageOps.fit(image, (max(1, round(width)), round(height)))
        if layout == 'D':
            card = ImageOps.expand(card, 3, 'white')
        card = card.convert('RGBA').rotate(angle, Image.Resampling.BICUBIC, expand=True)
        pos = round(cx - card.width / 2), round(cy - card.height / 2)
        shadow = Image.new('L', art.size)
        shadow.paste(128, (pos[0], pos[1] + 9, pos[0] + card.width, pos[1] + 9 + card.height), card)
        art.paste('black', (0, 0, w, h), shadow.filter(ImageFilter.GaussianBlur(14)))
        art.paste(card, pos, card)
    output = BytesIO()
    art.save(output, 'WEBP', quality=91, method=4)
    return output.getvalue()
