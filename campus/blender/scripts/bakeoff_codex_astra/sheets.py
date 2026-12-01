"""Assemble labeled verification sheets from the Blender renders."""
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[3] / 'references/bakeoff_char01/codex_astra/self_verify'

def sheet(rows, path):
    cell_w, cell_h = 300, 356
    wide = max(map(len,rows))
    page = Image.new('RGB',(cell_w*wide,(cell_h+30)*len(rows)), '#1f242b')
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype('C:/Windows/Fonts/segoeui.ttf',17)
    for y,row in enumerate(rows):
        for x,shot in enumerate(row):
            with Image.open(OUT/shot['file']) as image:
                image.thumbnail((cell_w,cell_h), Image.Resampling.LANCZOS)
                page.paste(image,(x*cell_w+(cell_w-image.width)//2,y*(cell_h+30)))
            label=f"{shot['clip']}   ·   {shot['view']}   ·   f{shot['frame']}"
            draw.text((x*cell_w+10,y*(cell_h+30)+cell_h+2),label,font=font,fill='#f0f0f0')
    page.save(OUT/path,quality=92,subsampling=0)

if __name__=='__main__':
    shots=json.loads((OUT/'renders.json').read_text())
    sheet([shots[i:i+3] for i in (0,3,6,9)],'locomotion.jpg')
    details=[shots[i] for i in (12,13,14,15,16,17,18,19)]
    sheet([details[:4],details[4:]],'details.jpg')
