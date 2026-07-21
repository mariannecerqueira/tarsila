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
    "salmao": "#D08576",   # cor principal - slides de abertura/CTA
    "creme": "#F7F6F1",    # cor principal - fundo padrao dos slides de conteudo
    "azul": "#5F8BB3",
    "verde": "#288456",
    "amarelo": "#F1D915",
    "marinho": "#264063",
}
PALETTE_ORDER = ["azul", "verde", "amarelo", "marinho"]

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
    """Recebe texto com **negrito** e `codigo`/termo-tecnico marcados e devolve
    lista de (palavra, estilo, glue), estilo em {"normal", "bold", "code"}.
    Negrito e so peso de fonte (sem caixa), igual ao destaque de enfase do
    modelo de referencia; "code" ganha uma pilula cinza monoespacada,
    reservada pra termos literais (comandos, nomes tecnicos), nao pra enfase
    comum. glue=True significa "sem espaco antes desta palavra" (pontuacao
    colada a um termo destacado, tipo "**termo**." - sem isso o render
    abriria um espaco falso antes do ponto)."""
    # Espacos entre um trecho **negrito**/`codigo` e o texto ao redor sempre
    # sobrevivem dentro dos pedacos de texto puro (o regex so isola os
    # marcadores, nunca engole espaco). Por isso a adjacencia real se le
    # assim: se o proximo pedaco e texto puro, o espaco (se existir) e o
    # primeiro caractere dele; se o proximo pedaco e negrito/codigo, o
    # espaco (se existir) e o ultimo caractere do pedaco de texto puro
    # anterior. Ler o ultimo caractere do proprio pedaco negrito/codigo
    # (que e sempre "*" ou "`") daria falso negativo - foi o bug da v1.
    tokens = []
    prev_raw = None
    for chunk in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text):
        if not chunk:
            continue
        is_bold = chunk.startswith("**") and chunk.endswith("**")
        is_code = chunk.startswith("`") and chunk.endswith("`")
        if is_bold:
            words, style = chunk[2:-2].split(), "bold"
        elif is_code:
            words, style = chunk[1:-1].split(), "code"
        else:
            words, style = chunk.split(), "normal"

        if is_bold or is_code:
            glue_first = prev_raw is not None and prev_raw != "" and not prev_raw[-1].isspace()
        else:
            glue_first = prev_raw is not None and not chunk[0].isspace()

        for i, w in enumerate(words):
            tokens.append((w, style, glue_first if i == 0 else False))
        prev_raw = chunk
    return tokens


def text_color_for_bg(hex_color):
    """Preto quase puro em fundos claros, quase branco em fundos escuros -
    o card pode usar qualquer cor da paleta, entao o texto precisa se ajustar."""
    r, g, b = hex_to_rgb(hex_color)
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return (24, 24, 22) if luminance > 140 else (245, 244, 240)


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
    bg_color="creme",
    badge_text=None,
    logo_path=None,
    asset_dir=None,
    show_arrow=False,
):
    """Reproduz o padrao de referencia (cartao quase full-bleed, titulo
    serifado regular, paragrafos espacados, poucas cores) em vez de uma
    grade colorida por slide. title_lines: lista de strings, uma por linha
    (quebras curtas, ja decididas por quem chama - a funcao nao tenta
    reenvolver o titulo, mas encolhe a fonte automaticamente se alguma linha
    nao couber na largura do cartao).

    body_text: uma ou mais linhas separadas por "\\n\\n" viram paragrafos
    com espacamento entre si (igual ao modelo de referencia, que nunca joga
    tudo num bloco unico). Dentro do texto, **negrito** marca enfase (so
    peso de fonte, sem caixa) e `assim` marca um termo literal/tecnico, que
    ganha uma pilula cinza monoespacada - use com moderacao, so pra comandos
    ou nomes tecnicos, nao pra enfase comum.

    bg_color: por padrao "creme" (fundo claro, quase branco) - e o que a
    maioria dos slides de conteudo deve usar. Reserve "salmao" (cor
    principal da marca) pros slides de abertura e CTA, e as cores
    secundarias da paleta pra variacao pontual, nao pra colorir todo slide.
    """
    card_color_hex = resolve_color(bg_color)
    card_color = hex_to_rgb(card_color_hex)
    text_color = text_color_for_bg(card_color_hex)

    img = Image.new("RGB", (WIDTH, HEIGHT), (12, 12, 12))
    draw = ImageDraw.Draw(img)

    # Cartao ticket quase full-bleed - so uma margem fina revela os cantos
    # arredondados contra o fundo preto, sem faixa de rodape separada
    margin = 22
    card_size = (WIDTH - margin * 2, HEIGHT - margin * 2)
    card_top = margin
    mask = ticket_card_mask(card_size, radius=48, notch_radius=32)
    card_layer = Image.new("RGB", card_size, card_color)
    img.paste(card_layer, (margin, card_top), mask)

    draw = ImageDraw.Draw(img)
    text_x = margin + 56
    content_right = margin + card_size[0] - 56

    # Contador de slide - pilula escura semitransparente, canto sup. direito
    counter_text = f"{index}/{total}"
    counter_font = load_font(30, kind="mono", asset_dir=asset_dir)
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    tw = odraw.textlength(counter_text, font=counter_font)
    pill_w, pill_h = tw + 48, 60
    pill_x1, pill_y1 = WIDTH - margin - 24 - pill_w, card_top + 34
    odraw.rounded_rectangle(
        [pill_x1, pill_y1, pill_x1 + pill_w, pill_y1 + pill_h], radius=pill_h // 2, fill=(0, 0, 0, 140)
    )
    odraw.text((pill_x1 + 24, pill_y1 + pill_h / 2), counter_text, font=counter_font,
                fill=(255, 255, 255, 255), anchor="lm")
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    header_bottom = card_top + 34
    # Badge opcional - canto sup. esquerdo
    if badge_text:
        badge_font = load_font(26, kind="mono", asset_dir=asset_dir)
        bw = draw.textlength(badge_text, font=badge_font)
        bpad = 26
        bx1, by1 = text_x, card_top + 34
        draw.rounded_rectangle([bx1, by1, bx1 + bw + bpad * 2, by1 + 56], radius=16, fill=(20, 20, 20))
        draw.text((bx1 + bpad, by1 + 28), badge_text, font=badge_font, fill="white", anchor="lm")
        header_bottom = by1 + 56

    # Titulo grande serifado (peso regular, como no modelo de referencia) -
    # encolhe a fonte ate todas as linhas caberem na largura do cartao
    title_max_width = content_right - text_x
    title_size = 76
    while title_size > 38:
        title_font = load_font(title_size, kind="serif", bold=False, asset_dir=asset_dir)
        widths = [draw.textlength(line, font=title_font) for line in title_lines]
        if max(widths, default=0) <= title_max_width:
            break
        title_size -= 4
    line_height = title_size * 1.12
    text_y = header_bottom + 46
    for line in title_lines:
        draw.text((text_x, text_y), line, font=title_font, fill=text_color)
        text_y += line_height

    # Corpo em paragrafos (separados por linha em branco), com termos em
    # negrito ou em pilula de codigo dentro de cada paragrafo
    if body_text:
        text_y += 26
        body_font = load_font(38, kind="serif", asset_dir=asset_dir)
        body_font_bold = load_font(38, kind="serif", bold=True, asset_dir=asset_dir)
        body_font_code = load_font(32, kind="mono", asset_dir=asset_dir)
        max_width = content_right - text_x
        space_w = draw.textlength(" ", font=body_font)
        chip_color = (30, 30, 30, 20) if text_color[0] < 128 else (0, 0, 0, 20)

        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_text) if p.strip()]
        for para in paragraphs:
            tokens = parse_highlights(para)
            line, line_width = [], 0
            lines = []
            for word, style, glue in tokens:
                f = {"bold": body_font_bold, "code": body_font_code}.get(style, body_font)
                pad = 20 if style == "code" else 0
                ww = draw.textlength(word, font=f) + pad
                lead = 0 if (not line or glue) else space_w
                if line_width + lead + ww > max_width and line:
                    lines.append(line)
                    line, line_width, lead = [], 0, 0
                line.append((word, style, glue))
                line_width += lead + ww

            if line:
                lines.append(line)

            for line in lines:
                x = text_x
                for i, (word, style, glue) in enumerate(line):
                    f = {"bold": body_font_bold, "code": body_font_code}.get(style, body_font)
                    if i > 0 and not glue:
                        x += space_w
                    ww = draw.textlength(word, font=f)
                    if style == "code":
                        pad = 10
                        draw.rounded_rectangle(
                            [x - pad, text_y - 2, x + ww + pad, text_y + 44],
                            radius=10, fill=(0, 0, 0, 24) if text_color[0] > 128 else (255, 255, 255, 30)
                        )
                    draw.text((x, text_y), word, font=f, fill=text_color)
                    x += ww
                text_y += 56
            text_y += 22  # respiro entre paragrafos

    # Rodape dentro do proprio cartao: logo pequeno (canto inf. esquerdo) e,
    # so quando pedido, seta de "continue lendo" (canto inf. direito) -
    # nao em toda a sequencia, so onde faz sentido convidar o swipe
    footer_y = card_top + card_size[1] - 70
    if logo_path and os.path.isfile(logo_path):
        logo = Image.open(logo_path).convert("RGBA")
        logo.thumbnail((150, 54))
        img.paste(logo, (text_x, footer_y - logo.height // 2), logo)

    if show_arrow:
        draw = ImageDraw.Draw(img)
        arrow_font = load_font(46, kind="serif", bold=False, asset_dir=asset_dir)
        aw = draw.textlength("→", font=arrow_font)
        draw.text((content_right - aw, footer_y - 23), "→", font=arrow_font, fill=text_color)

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
                bg_color=slide.get("bg_color", "creme"),
                badge_text=slide.get("badge"),
                logo_path=logo_path,
                asset_dir=asset_dir,
                show_arrow=slide.get("show_arrow", False),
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
