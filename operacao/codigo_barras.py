"""Code 128 (conjunto B) em SVG, para imprimir etiquetas em impressora comum."""

PADROES = [
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
    "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
    "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
    "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
    "114131", "311141", "411131", "211412", "211214", "211232", "2331112",
]
INICIO_B, PARADA = 104, 106


def code128_svg(texto, altura=60, modulo=2):
    valores = [ord(c) - 32 for c in texto]
    if any(v < 0 or v > 94 for v in valores):
        raise ValueError("Code 128-B aceita só caracteres ASCII visíveis")
    soma = INICIO_B + sum(v * i for i, v in enumerate(valores, start=1))
    simbolos = [INICIO_B, *valores, soma % 103, PARADA]
    barras, x, preto = [], 10 * modulo, True  # 10 módulos de margem
    for s in simbolos:
        for largura in PADROES[s]:
            w = int(largura) * modulo
            if preto:
                barras.append(f'<rect x="{x}" y="0" width="{w}" height="{altura}"/>')
            x += w
            preto = not preto
        preto = True
    total = x + 10 * modulo
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {altura}" width="{total}" height="{altura}" '
            f'role="img" aria-label="{texto}">' + "".join(barras) + "</svg>")
