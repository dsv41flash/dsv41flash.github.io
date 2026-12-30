"""MuPDF control for the font-embedding read (different codebase: pymupdf/MuPDF 1.28.6).
Per page it prints each font with the extension of the font PROGRAM MuPDF found in the file.
'ext' == 'n/a' means MuPDF found no embedded font program. Type3 is normalised to YES here
because its glyphs live in the file as procedures, which is the same rule the checker uses.
Subset prefixes (ABCDEF+) are stripped so the two tools can be compared by base name."""
import sys, pymupdf

def base(b):
    b = (b or "").lstrip("/")
    if len(b) > 7 and b[6] == "+":
        return b[7:]
    return b

for path in sys.argv[1:]:
    d = pymupdf.open(path)
    print("==", path, "| pages", d.page_count)
    for p in d:
        seen = {}
        for f in p.get_fonts(full=True):
            xref, ext, ftype, bf = f[0], f[1], f[2], base(f[3])
            emb = "YES" if (ext != "n/a" or ftype == "Type3") else "NO"
            seen[(bf, emb)] = (emb, ext or "n/a", ftype)
        for (bf, emb), (e, ext, ftype) in sorted(seen.items()):
            print("   page %d: %-14s embedded=%s  %s (ext=%s)"
                  % (p.number + 1, ftype, e, bf, ext))
