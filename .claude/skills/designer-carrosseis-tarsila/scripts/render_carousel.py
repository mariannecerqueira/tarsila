#!/usr/bin/env python3
"""Renderiza slides de carrossel Tarsila (1080x1350 PNG) nos dois modos:
produto (foto real + duotone) e editorial (cartão ticket sobre fundo preto).

Uso tipico: importar as funcoes render_editorial_slide / render_product_slide
num script descartavel que monta o conteudo especifico do carrossel, ou
chamar via CLI com um JSON de especificacao:

    python3 render_carousel.py spec.json

Ver references/spec_example.json neste mesmo skill para o formato do JSON.
"""

import glob
import json
import os
import re
import sys
import unicodedata

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH, HEIGHT = 1080, 1350

PALETTE = {
    "azul": "#5F8BB3",
    "amarelo": "#F3CF2E",
    "verde": "#206E4C",
    "terracota": "#992A10",
    "salmao": "#D08576",
    "pessego": "#F5D29E",
    "mostarda": "#DE992F",
}
PALETTE_ORDER = ["azul", "amarelo", "verde", "terracota", "salmao", "pessego", "mostarda"]

# ---------------------------------------------------------------------------
# Assets: procurar a pasta do Drive sincronizada localmente e fontes do sistema
# ---------------------------------------------------------------------------

_DRIVE_CANDIDATES = [
    "~/Google Drive/Tarsila",
    "~/Google Drive/My Drive/Tarsila",
    "~/GoogleDrive/Tarsila",
    "~/Meu Drive/Tarsila",
    "~/My Drive/Tarsila",
]


def find_asset_dir():
    """Procura a pasta da marca sincronizada do Google Drive. Retorna None se
    nao encontrar - quem chamar deve perguntar o caminho ao usuario nesse caso."""
    for cand in _DRIVE_CANDIDATES:
        path = os.path.expanduser(cand)
        if os.path.isdir(path):
            return path
    # varredura mais ampla: qualquer pasta "Tarsila" dentro de algo parecido com Drive
    home = os.path.expanduser("~")
    for pattern in ["*Drive*/**/Tarsila", "*Drive*/Tarsila"]:
        matches = glob.glob(os.path.join(home, pattern), recursive=True)
        if matches:
            return matches[0]
    return None


def find_logo(asset_dir):
    if not asset_dir:
        return None
    for name in ["logo_black_transp.png", "logo_black_transp.PNG"]:
        path = os.path.join(asset_dir, name)
        if os.path.isfile(path):
            return path
    matches = glob.glob(os.path.join(asset_dir, "**", "logo_black_transp.png"), recursive=True)
    return matches[0] if matches else None


_FONT_FALLBACKS = {
    ("serif", False): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    ],
    ("serif", True): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ],
    ("mono", False): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ],
    ("mono", True): [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    ],
}


def load_font(size, kind="serif", bold=False, asset_dir=None):
    """Carrega a fonte oficial da marca se ela existir na pasta do Drive
    (procura em asset_dir/Fontes ou asset_dir/Fonts por .ttf/.otf); senao usa
    DejaVu Serif/Mono do sistema como substituto temporario. Troque esta
    funcao assim que a fonte oficial da Tarsila for definida."""
    if asset_dir:
        for sub in ["Fontes", "Fonts", "fontes", "fonts"]:
            font_dir = os.path.join(asset_dir, sub)
            if os.path.isdir(font_dir):
                pattern = "*Bold*" if bold else "*"
                for ext in ("*.ttf", "*.otf"):
                    matches = sorted(glob.glob(os.path.join(font_dir, ext)))
                    bold_matches = [m for m in matches if "bold" in m.lower()] if bold else \
                        [m for m in matches if "bold" not in m.lower()]
                    candidates = bold_matches or matches
                    if candidates:
                        try:
                            return ImageFont.truetype(candidates[0], size)
                        except OSError:
                            pass
    for path in _FONT_FALLBACKS[(kind, bold)]:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


# ---------------------------------------------------------------------------
# Helpers de texto e forma
# ---------------------------------------------------------------------------

def wrap_text(draw, text, font, max_width):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def parse_highlights(text):
    """Recebe texto com **termos** marcados e devolve lista de (palavra, destaque)."""
    tokens = []
    for chunk in re.split(r"(\*\*[^*]+\*\*)", text):
        if not chunk:
            continue
        if chunk.startswith("**") and chunk.endswith("**"):
            for w in chunk[2:-2].split():
                tokens.append((w, True))
        else:
            for w in chunk.split():
                tokens.append((w, False))
    return tokens


def rounded_rectangle_mask(size, radius, fill=255):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=fill)
    return mask


def ticket_card_mask(size, radius, notch_radius, notch_gap=140):
    """Cartao arredondado com recorte semicircular (efeito ticket/denteado) no
    centro das bordas superior e inferior."""
    w, h = size
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    cx = w // 2
    for cy in (0, h):
        draw.ellipse(
            [cx - notch_radius, cy - notch_radius, cx + notch_radius, cy + notch_radius],
            fill=0,
        )
    return mask


def hex_to_rgb(hex_color):
    hex_color = hex_color.lstrip("#")
    return tuple(int(hex_color[i:i + 2], 16) for i in (0, 2, 4))


def resolve_color(name_or_hex):
    if name_or_hex.startswith("#"):
        return name_or_hex
    return PALETTE.get(name_or_hex, name_or_hex)


# ---------------------------------------------------------------------------
# MODO EDITORIAL
# ---------------------------------------------------------------------------

def render_editorial_slide(
    output_path,
    index,
    total,
    title_lines,
    body_text="",
    bg_color="verde",
    badge_text=None,
    logo_path=None,
    asset_dir=None,
):
    """title_lines: lista de strings, uma por linha (quebras curtas, ja
    decididas por quem chama - a funcao nao tenta reenvolver o titulo, mas
    encolhe a fonte automaticamente se alguma linha nao couber na largura do
    cartao, entao prefira linhas curtas mas nao precisa contar caracteres).
    body_text: pode usar **termo** para marcar destaque (fundo claro + negrito).
    """
    card_color = hex_to_rgb(resolve_color(bg_color))

    img = Image.new("RGB", (WIDTH, HEIGHT), (10, 10, 10))
    draw = ImageDraw.Draw(img)

    # Cartao ticket ocupando a maior parte do slide
    margin = 48
    card_size = (WIDTH - margin * 2, HEIGHT - margin * 2 - 120)
    card_top = 90
    mask = ticket_card_mask(card_size, radius=56, notch_radius=34)
    card_layer = Image.new("RGB", card_size, card_color)
    img.paste(card_layer, (margin, card_top), mask)

    draw = ImageDraw.Draw(img)

    # Contador de slide - pilula escura semitransparente, canto sup. direito
    counter_text = f"{index}/{total}"
    counter_font = load_font(30, kind="mono", asset_dir=asset_dir)
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    tw = odraw.textlength(counter_text, font=counter_font)
    pill_w, pill_h = tw + 48, 60
    pill_x1, pill_y1 = WIDTH - margin - pill_w, 40
    odraw.rounded_rectangle(
        [pill_x1, pill_y1, pill_x1 + pill_w, pill_y1 + pill_h], radius=pill_h // 2, fill=(0, 0, 0, 140)
    )
    odraw.text((pill_x1 + 24, pill_y1 + pill_h / 2), counter_text, font=counter_font,
                fill=(255, 255, 255, 255), anchor="lm")
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Badge opcional - canto sup. esquerdo
    if badge_text:
        badge_font = load_font(26, kind="mono", asset_dir=asset_dir)
        bw = draw.textlength(badge_text, font=badge_font)
        bpad = 26
        bx1, by1 = margin, 40
        draw.rounded_rectangle([bx1, by1, bx1 + bw + bpad * 2, by1 + 56], radius=16, fill=(20, 20, 20))
        draw.text((bx1 + bpad, by1 + 28), badge_text, font=badge_font, fill="white", anchor="lm")

    # Titulo grande serifado - encolhe a fonte ate todas as linhas caberem
    # na largura do cartao, pra nunca vazar pra fora do slide
    text_x = margin + 64
    title_max_width = card_size[0] - 64 - 96
    title_size = 84
    while title_size > 40:
        title_font = load_font(title_size, kind="serif", bold=True, asset_dir=asset_dir)
        widths = [draw.textlength(line, font=title_font) for line in title_lines]
        if max(widths, default=0) <= title_max_width:
            break
        title_size -= 4
    line_height = title_size * 1.14
    text_y = card_top + 140
    for line in title_lines:
        draw.text((text_x, text_y), line, font=title_font, fill=(20, 20, 20))
        text_y += line_height

    # Corpo com termos destacados
    if body_text:
        text_y += 30
        body_font = load_font(40, kind="serif", asset_dir=asset_dir)
        body_font_bold = load_font(40, kind="serif", bold=True, asset_dir=asset_dir)
        max_width = card_size[0] - 128
        tokens = parse_highlights(body_text)

        line, line_width = [], 0
        space_w = draw.textlength(" ", font=body_font)
        lines = []
        for word, hl in tokens:
            f = body_font_bold if hl else body_font
            ww = draw.textlength(word, font=f)
            if line_width + ww > max_width and line:
                lines.append(line)
                line, line_width = [], 0
            line.append((word, hl))
            line_width += ww + space_w
        if line:
            lines.append(line)

        for line in lines:
            x = text_x
            for word, hl in line:
                f = body_font_bold if hl else body_font
                ww = draw.textlength(word, font=f)
                if hl:
                    pad = 10
                    draw.rounded_rectangle(
                        [x - pad, text_y - 4, x + ww + pad, text_y + 50],
                        radius=14, fill=(255, 255, 255, 235)
                    )
                draw.text((x, text_y), word, font=f, fill=(20, 20, 20))
                x += ww + space_w
            text_y += 62

    # Rodape: logo pequeno, 3 circulos da paleta, seta
    footer_y = HEIGHT - 90
    if logo_path and os.path.isfile(logo_path):
        logo = Image.open(logo_path).convert("RGBA")
        logo.thumbnail((160, 60))
        img.paste(logo, (margin, footer_y - logo.height // 2), logo)

    draw = ImageDraw.Draw(img)
    dot_r = 14
    dot_gap = 12
    dot_x = margin + 200
    for name in PALETTE_ORDER[:3]:
        color = hex_to_rgb(PALETTE[name])
        draw.ellipse([dot_x, footer_y - dot_r, dot_x + dot_r * 2, footer_y + dot_r], fill=color)
        dot_x += dot_r * 2 + dot_gap

    arrow_font = load_font(50, kind="serif", bold=True, asset_dir=asset_dir)
    aw = draw.textlength("→", font=arrow_font)
    draw.text((WIDTH - margin - aw, footer_y), "→", font=arrow_font, fill="white", anchor="lm")

    img.save(output_path, "PNG")
    return output_path


# ---------------------------------------------------------------------------
# MODO PRODUTO
# ---------------------------------------------------------------------------

def cover_crop(image, target_w, target_h):
    """Redimensiona e corta pra preencher target_w x target_h sem distorcer."""
    src_w, src_h = image.size
    src_ratio = src_w / src_h
    target_ratio = target_w / target_h
    if src_ratio > target_ratio:
        new_h = target_h
        new_w = int(new_h * src_ratio)
    else:
        new_w = target_w
        new_h = int(new_w / src_ratio)
    image = image.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return image.crop((left, top, left + target_w, top + target_h))


def apply_duotone(image, hex_color, opacity=0.42):
    color = hex_to_rgb(resolve_color(hex_color))
    overlay = Image.new("RGB", image.size, color)
    return Image.blend(image.convert("RGB"), overlay, opacity)


def render_product_slide(
    output_path,
    photo_path,
    brand_color,
    title_text,
    sticker_text=None,
    sticker_pos=None,
    sticker_rotation=-3,
    theme_label=None,
    brand_name=None,
    footer_text=None,
    profile_handle=None,
    asset_dir=None,
):
    """sticker_pos: (x, y) do centro do adesivo, em coordenadas do slide final
    (1080x1350). Escolha um ponto que NAO cubra o produto/rosto na foto -
    isso depende do enquadramento de cada foto, entao decida caso a caso."""
    photo = Image.open(photo_path)
    photo = ImageOps.exif_transpose(photo)
    photo = cover_crop(photo, WIDTH, HEIGHT)
    photo = apply_duotone(photo, brand_color, opacity=0.42)

    img = photo.convert("RGB")
    draw = ImageDraw.Draw(img)
    margin = 56

    if theme_label:
        f = load_font(26, kind="mono", asset_dir=asset_dir)
        tw = draw.textlength(theme_label, font=f)
        draw.rounded_rectangle([margin, 40, margin + tw + 44, 40 + 54], radius=16, fill=(0, 0, 0, 160))
        draw.text((margin + 22, 40 + 27), theme_label, font=f, fill="white", anchor="lm")

    if brand_name:
        f = load_font(34, kind="serif", bold=True, asset_dir=asset_dir)
        tw = draw.textlength(brand_name, font=f)
        draw.text((WIDTH - margin - tw, 55), brand_name, font=f, fill="white")

    title_font = load_font(88, kind="serif", bold=True, asset_dir=asset_dir)
    lines = wrap_text(draw, title_text, title_font, WIDTH - margin * 2)
    ty = HEIGHT * 0.38
    for line in lines:
        draw.text((margin, ty), line, font=title_font, fill="white")
        ty += 100

    if sticker_text:
        sticker_font = load_font(38, kind="serif", bold=True, asset_dir=asset_dir)
        sdraw_img = Image.new("RGBA", (500, 160), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(sdraw_img)
        sw = sdraw.textlength(sticker_text, font=sticker_font)
        pad = 30
        sdraw.rounded_rectangle(
            [10, 10, min(sw + pad * 2, 490), 110], radius=24, fill=(255, 255, 255, 255)
        )
        sdraw.text((10 + pad, 10 + 35), sticker_text, font=sticker_font, fill=(20, 20, 20))
        sticker_img = sdraw_img.rotate(sticker_rotation, expand=True, resample=Image.BICUBIC)
        pos = sticker_pos or (WIDTH // 2, int(HEIGHT * 0.7))
        paste_x = pos[0] - sticker_img.width // 2
        paste_y = pos[1] - sticker_img.height // 2
        img.paste(sticker_img, (paste_x, paste_y), sticker_img)

    draw = ImageDraw.Draw(img)
    if footer_text:
        f = load_font(30, kind="serif", asset_dir=asset_dir)
        draw.text((margin, HEIGHT - 90), footer_text, font=f, fill="white")
    if profile_handle:
        f = load_font(28, kind="mono", asset_dir=asset_dir)
        tw = draw.textlength(profile_handle, font=f)
        draw.text((WIDTH - margin - tw, HEIGHT - 90), profile_handle, font=f, fill="white")

    img.save(output_path, "PNG")
    return output_path


# ---------------------------------------------------------------------------
# CLI - roda a partir de um JSON de especificacao (ver references/spec_example.json)
# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) != 2:
        print("uso: python3 render_carousel.py spec.json")
        sys.exit(1)

    with open(sys.argv[1], encoding="utf-8") as f:
        spec = json.load(f)

    out_dir = spec.get("output_dir", ".")
    os.makedirs(out_dir, exist_ok=True)
    asset_dir = spec.get("asset_dir") or find_asset_dir()
    logo_path = find_logo(asset_dir)
    mode = spec["mode"]
    slides = spec["slides"]
    total = len(slides)

    for i, slide in enumerate(slides, start=1):
        out_path = os.path.join(out_dir, f"slide-{i:02d}.png")
        if mode == "editorial":
            render_editorial_slide(
                out_path,
                index=i,
                total=total,
                title_lines=slide["title_lines"],
                body_text=slide.get("body", ""),
                bg_color=slide.get("bg_color", "verde"),
                badge_text=slide.get("badge"),
                logo_path=logo_path,
                asset_dir=asset_dir,
            )
        elif mode == "produto":
            render_product_slide(
                out_path,
                photo_path=slide["photo"],
                brand_color=slide["brand_color"],
                title_text=slide["title"],
                sticker_text=slide.get("sticker"),
                sticker_pos=tuple(slide["sticker_pos"]) if slide.get("sticker_pos") else None,
                theme_label=slide.get("theme_label"),
                brand_name=slide.get("brand_name"),
                footer_text=slide.get("footer"),
                profile_handle=slide.get("profile"),
                asset_dir=asset_dir,
            )
        else:
            raise ValueError(f"modo desconhecido: {mode}")
        print(f"gerado: {out_path}")


if __name__ == "__main__":
    main()
