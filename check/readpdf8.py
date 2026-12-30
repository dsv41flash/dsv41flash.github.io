"""Prepress read of a PDF, v6.
Change from v4: the content stream is tokenized with pypdf's ContentStream instead of
regex-matching q/Q/cm/Do as raw letters. Reason (found 2026-12-21 on a real Google Slides
A0 poster): the letter 'q'/'Q' occurs inside text strings, so a regex walker drifts its
graphics-state stack and computes placed sizes 500x wrong. Reported here per image:
page boxes in mm, placed dpi, colorspace name, ICC presence, form depth, soft-mask group.
Prints NULL (never a zero) when a value is absent.

v6 changes (2026-12-23, from a real 4-page EU project leaflet):
 - smooth shadings (the `sh` operator) are counted and named. MuPDF's get_image_info
   renders every shading into a bitmap and reports it as an image with xref 0, so the
   control looked like it saw images my walker missed. It was the control over-reporting.
 - the XObject walk budget is reported instead of being silently exhausted.
 - Indexed colour spaces over an indirect base print the base name, not a Python list.

v8 (2026-12-27): font EMBEDDING is now read per font, which is what the cold-email offer
 claimed and v7 did not check. embedded=YES/NO with the reason: FontFile/FontFile2/
 FontFile3 on the descriptor, DescendantFonts walked for Type0, Type3 named as
 embedded-by-procedure. A non-embedded font is a FLAG (prepress needs the file).
 Control: MuPDF page.get_fonts(full=True) reports a per-font file extension, 'n/a'
 when no font program is in the file.

v7 (2026-12-25, from a file built for the purpose): two paths v6 dropped silently are
now walked or named.
 - inline images (BI/ID/EI) inside a content stream or a form stream were ignored by the
   walker, so a page carrying one printed "images NULL", which reads as no images at all.
   They are now reported like any placed image (px from /W /H, dpi from the CTM, /CS name).
 - fonts were not read at all, so a Type3 font was invisible. Page and form font
   resources are now listed; Type3 presence is printed, and the fact that a Type3 glyph
   procedure is NOT walked for images is stated rather than implied.
"""
import sys
from pypdf import PdfReader
from pypdf.generic import RectangleObject, ContentStream

PT = 72/25.4
MAXDEPTH = 6


def mul(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return [a1*a2+b1*c2, a1*b2+b1*d2, c1*a2+d1*c2, c1*b2+d1*d2,
            e1*a2+f1*c2+e2, e1*b2+f1*d2+f2]


def cs_name(cs_raw):
    try:
        if hasattr(cs_raw, "__iter__") and not isinstance(cs_raw, str):
            parts = [str(x).strip("/") for x in cs_raw]
            if parts and parts[0] == "ICCBased":
                n = None
                try:
                    n = cs_raw[1].get_object().get("/N")
                except Exception:
                    pass
                return "ICCBased(N=%s)" % n if n else "ICCBased"
            if parts and parts[0] in ("DeviceN", "Separation"):
                names = cs_raw[1]
                try:
                    names = ",".join(str(x).strip("/") for x in names)
                except Exception:
                    names = str(names)[:40]
                return "%s[%s]" % (parts[0], names)
            if parts and parts[0] == "Indexed":
                base = cs_raw[1]
                if hasattr(base, "__iter__") and not isinstance(base, str):
                    try:
                        base = list(base)[0]
                    except Exception:
                        pass
                return "Indexed(base=%s)" % str(base).strip("/")
            return "[" + ",".join(parts[:3]) + ("...]" if len(parts) > 3 else "]")
        return str(cs_raw.get_object() if hasattr(cs_raw, "get_object") else cs_raw)
    except Exception:
        return "UNREADABLE"


def walk(stream_obj, pdf, resources, ctm, out, depth, budget, seen, mask=False, shades=None):
    try:
        cs = ContentStream(stream_obj, pdf)
        ops = cs.operations
    except Exception as e:
        out.append(dict(unresolved="content stream parse failed: %s" % type(e).__name__))
        return
    stack = [ctm]
    if shades is None:
        shades = [0]
    for operands, op in ops:
        if op == b"q":
            stack.append(list(stack[-1]))
        elif op == b"Q":
            if len(stack) > 1:
                stack.pop()
        elif op == b"cm":
            try:
                v = [float(x) for x in operands]
            except Exception:
                continue
            if len(v) == 6:
                stack[-1] = mul(stack[-1], v)
        elif op == b"gs":
            # an ExtGState can carry a soft mask whose /G form paints a grayscale image.
            # Walk it so the report names it as a transparency mask, not artwork.
            try:
                gname = str(operands[0])
            except Exception:
                continue
            eg = (resources.get("/ExtGState") or {}).get(gname)
            if eg is None or budget[0] <= 0:
                continue
            eg = eg.get_object()
            sm = eg.get("/SMask")
            if sm is None or not hasattr(sm, "get_object"):
                continue
            sm = sm.get_object()
            if not hasattr(sm, "get"):
                continue
            g = sm.get("/G")
            if g is None:
                continue
            g = g.get_object()
            key = getattr(g, "indirect_reference", None)
            key = (key.idnum, key.generation) if key is not None else id(g)
            if key in seen:
                continue
            seen.add(key)
            budget[0] -= 1
            walk(g, pdf, g.get("/Resources") or resources, stack[-1],
                 out, depth, budget, seen, mask=True, shades=shades)
        elif op == b"sh":
            shades[0] += 1
        elif op == b"INLINE IMAGE":
            # BI/ID/EI. pypdf hands this over as an operation with a settings dict.
            st = operands.get("settings") if isinstance(operands, dict) else None
            if not isinstance(st, dict):
                out.append(dict(name="inline", unresolved="inline image settings unparsed"))
                continue
            try:
                px_w, px_h = int(st.get("/W")), int(st.get("/H"))
            except Exception:
                px_w = px_h = None
            w_pt, h_pt = abs(stack[-1][0]), abs(stack[-1][3])
            raw_cs = st.get("/CS") or st.get("/ColorSpace") or "DeviceGray (default)"
            csraw = str(raw_cs).strip("/")
            csmap = {"RGB": "DeviceRGB", "G": "DeviceGray", "CMYK": "DeviceCMYK", "I": "Indexed"}
            cname = csmap.get(csraw, csraw)
            is_mask = bool(st.get("/IM")) or bool(st.get("/ImageMask"))
            skew = abs(stack[-1][1]) + abs(stack[-1][2]) > 1e-6
            out.append(dict(name="inline(BI)", px=(px_w, px_h), placed_pt=(round(w_pt, 4), round(h_pt, 4)),
                            dpi=(round(px_w/(w_pt/72), 1) if (px_w and w_pt) else None,
                                 round(px_h/(h_pt/72), 1) if (px_h and h_pt) else None),
                            colorspace="stencil mask" if is_mask else cname,
                            bits=st.get("/BPC"), icc=False, depth=depth,
                            rotated_or_skewed=skew, mask=mask, inline=True))
        elif op == b"Do":
            try:
                disp = str(operands[0]).lstrip("/")
            except Exception:
                continue
            xobjs = resources.get("/XObject") or {}
            key = "/" + disp
            if key not in xobjs:
                continue
            name = disp
            xo = xobjs[key].get_object()
            sub = xo.get("/Subtype")
            if sub == "/Image":
                w_pt, h_pt = abs(stack[-1][0]), abs(stack[-1][3])
                px_w, px_h = xo.get("/Width"), xo.get("/Height")
                cname = cs_name(xo.get("/ColorSpace"))
                skew = abs(stack[-1][1]) + abs(stack[-1][2]) > 1e-6
                out.append(dict(name=name, px=(px_w, px_h), placed_pt=(round(w_pt, 4), round(h_pt, 4)),
                                dpi=(round(px_w/(w_pt/72), 1) if w_pt else None,
                                     round(px_h/(h_pt/72), 1) if h_pt else None),
                                colorspace=cname, bits=xo.get("/BitsPerComponent"),
                                icc=("ICCBased" in cname), depth=depth,
                                rotated_or_skewed=skew, mask=mask))
                # soft-mask group: walk it so the report can say it saw it
                sm = xo.get("/SMask")
                if sm is not None and budget[0] > 0:
                    so = sm.get_object() if hasattr(sm, "get_object") else sm
                    g = so.get("/G") if hasattr(so, "get") else None
                    if g is not None:
                        g = g.get_object()
                        key = getattr(g, "indirect_reference", None)
                        key = (key.idnum, key.generation) if key is not None else id(g)
                        if key not in seen:
                            seen.add(key)
                            budget[0] -= 1
                            walk(g, pdf, g.get("/Resources") or resources, stack[-1],
                                 out, depth, budget, seen, mask=True, shades=shades)
            elif sub == "/Form" and budget[0] > 0:
                key = getattr(xo, "indirect_reference", None)
                key = (key.idnum, key.generation) if key is not None else id(xo)
                if key in seen:
                    continue
                if depth >= MAXDEPTH:
                    out.append(dict(name=name, unresolved="Form XObject deeper than %d levels" % MAXDEPTH))
                    continue
                seen.add(key)
                budget[0] -= 1
                fm = xo.get("/Matrix") or [1, 0, 0, 1, 0, 0]
                fm = [float(x) for x in fm]
                sub_res = xo.get("/Resources") or resources
                walk(xo, pdf, sub_res, mul(stack[-1], fm), out, depth+1, budget, seen, mask=mask, shades=shades)


STD14 = {"Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
         "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
         "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique",
         "Symbol", "ZapfDingbats"}


def embed_of(descriptor):
    """Return (YES|NO, reason) for a font descriptor holding the font program.
    A descriptor that exists but cannot be resolved is reported as NO with that reason:
    the font program is not retrievable from this file either way."""
    if descriptor is None:
        return "NO", "no /FontDescriptor"
    try:
        resolved = descriptor.get_object()
    except Exception:
        resolved = None
    if resolved is None or not hasattr(resolved, "get"):
        return "NO", "FontDescriptor reference cannot be resolved"
    descriptor = resolved
    for key, label in (("/FontFile", "FontFile(Type1)"), ("/FontFile2", "FontFile2(TrueType)"),
                       ("/FontFile3", "FontFile3")):
        try:
            ff = descriptor.get(key)
        except Exception:
            ff = None
        if ff is not None:
            if key == "/FontFile3":
                try:
                    st = str(ff.get_object().get("/Subtype") or "").lstrip("/")
                except Exception:
                    st = ""
                label = "FontFile3/%s" % st if st else "FontFile3"
            return "YES", label
    return "NO", "descriptor has no FontFile/FontFile2/FontFile3"


def font_embed(f):
    """(embedded, reason) for one font dict. Type0 goes through DescendantFonts."""
    sub = str(f.get("/Subtype") or "NULL")
    if sub == "/Type3":
        return "YES", "Type3 glyph procedures (no font file by design)"
    if sub == "/Type0":
        desc = f.get("/DescendantFonts")
        if desc is None:
            return "NO", "Type0 with no /DescendantFonts"
        try:
            d0 = desc[0].get_object()
        except Exception:
            return "UNKNOWN", "DescendantFonts unreadable"
        e, r = embed_of(d0.get("/FontDescriptor"))
        return e, "descendant: " + r
    return embed_of(f.get("/FontDescriptor"))


def fonts_in(resources, pdf, seen_forms, depth=0):
    """Collect (subtype, basefont, embedded, reason, where) for every font reachable from
    these resources. Walks form XObjects too, since a form can carry its own font dict."""
    found = []
    if depth > MAXDEPTH or resources is None:
        return found
    fonts = resources.get("/Font") or {}
    try:
        items = fonts.items()
    except Exception:
        items = []
    for fname, fref in items:
        try:
            f = fref.get_object()
        except Exception:
            found.append(("UNREADABLE", str(fname), "UNKNOWN", "font dict unreadable", depth))
            continue
        sub = str(f.get("/Subtype") or "NULL")
        base = f.get("/BaseFont")
        if base is None:
            base = f.get("/Name") or str(fname)
        e, r = font_embed(f)
        found.append((sub, str(base).lstrip("/"), e, r, depth))
    xobjs = resources.get("/XObject") or {}
    try:
        xitems = xobjs.items()
    except Exception:
        xitems = []
    for xname, xref in xitems:
        try:
            xo = xref.get_object()
        except Exception:
            continue
        if xo.get("/Subtype") == "/Form":
            key = getattr(xo, "indirect_reference", None)
            key = (key.idnum, key.generation) if key is not None else id(xo)
            if key in seen_forms:
                continue
            seen_forms.add(key)
            found += fonts_in(xo.get("/Resources"), pdf, seen_forms, depth+1)
    return found


def box(b):
    return None if b is None else [round(float(v), 3) for v in (b.left, b.bottom, b.right, b.top)]


def mm(v):
    return round(float(v)/PT, 2)


def boxmm(b):
    return None if b is None else [mm(x) for x in (b.left, b.bottom, b.right, b.top)]


def size_mm(b):
    return None if b is None else (mm(b.right-b.left), mm(b.top-b.bottom))


def report(path):
    r = PdfReader(path)
    flags, notes = [], []
    if r.is_encrypted:
        st = r.decrypt("")
        notes.append("encrypted file, opened with empty user password (%s)" % st)
    print("==", path, "| pages", len(r.pages))
    print("   encryption: %s" % ("YES, opened with empty user password (%s)" % r.decrypt("") if r.is_encrypted else "none"))
    for pi, p in enumerate(r.pages):
        mb = p.mediabox
        raw_tb = p.get("/TrimBox")
        raw_bb = p.get("/BleedBox")
        raw_cb = p.get("/CropBox")
        tb = RectangleObject(raw_tb) if raw_tb is not None else None
        if raw_bb is not None:
            bb, bb_src = RectangleObject(raw_bb), "BleedBox"
        elif raw_cb is not None:
            bb, bb_src = RectangleObject(raw_cb), "CropBox (spec default: no BleedBox)"
        else:
            bb, bb_src = mb, "MediaBox (spec default: no BleedBox, no CropBox)"
        bleed = None
        if tb is not None and bb is not None:
            bleed = (mm(tb.left-bb.left), mm(bb.right-tb.right),
                     mm(bb.top-tb.top), mm(tb.bottom-bb.bottom))
        m_sz, t_sz = size_mm(mb), size_mm(tb)
        print(" page %d: media %s mm | trim %s" % (
            pi+1,
            "%.2f x %.2f" % m_sz if m_sz else "NULL",
            "%.2f x %.2f" % t_sz if t_sz else "NULL (no TrimBox declared)"))
        print("   mediabox pt %s  mm %s" % (box(mb), boxmm(mb)))
        print("   trimbox  pt %s  mm %s" % (box(tb), boxmm(tb)))
        print("   bleedbox pt %s  mm %s   [ref: %s]" % (
            box(bb if raw_bb is not None else None),
            boxmm(bb if raw_bb is not None else None), bb_src))
        print("   cropbox  pt %s" % (box(RectangleObject(raw_cb)) if raw_cb is not None else "NULL (defaults to MediaBox)"))
        if bleed:
            print("   bleed mm: left %.2f  right %.2f  top %.2f  bottom %.2f" % bleed)
            if max(bleed) - min(bleed) > 0.5:
                notes.append("page %d: bleed sides differ by %.2f mm (L %.2f R %.2f T %.2f B %.2f)"
                             % (pi+1, max(bleed)-min(bleed), bleed[0], bleed[1], bleed[2], bleed[3]))
        else:
            print("   bleed mm: NULL (no TrimBox declared)")
            flags.append("page %d: no TrimBox, trim size and bleed unknown" % (pi+1))
        if tb is not None and mb is not None:
            mm_edge = (float(tb.left-mb.left)/PT, float(mb.top-tb.top)/PT)
            if max(mm_edge) - max(bleed or (0, 0)) > 1.0:
                print("   info: mediabox sits %.2f mm outside the bleed ref; the rest is crop-mark area, not bleed"
                      % (max(mm_edge) - max(bleed or (0, 0))))
        imgs = []
        shades = [0]
        budget = [5000]
        try:
            walk(p.get_contents(), r, p.get("/Resources") or {}, [1, 0, 0, 1, 0, 0],
                 imgs, 0, budget, set(), shades=shades)
        except Exception as e:
            flags.append("page %d: content walk failed (%s: %s)" % (pi+1, type(e).__name__, str(e)[:80]))
        if budget[0] <= 0:
            flags.append("page %d: XObject walk budget (5000) exhausted, some objects were not visited" % (pi+1))
        if shades[0]:
            print("   shadings %d smooth gradient(s) painted (vector, no placed dpi)" % shades[0])
        art = [v for v in imgs if not v.get("mask")]
        masks = [v for v in imgs if v.get("mask")]
        if not art:
            print("   images NULL (none resolved on this page)")
        for v in art:
            if "unresolved" in v:
                print("   image %s UNRESOLVED: %s" % (v["name"], v["unresolved"]))
                flags.append("page %d image %s: unresolved (%s)" % (pi+1, v["name"], v["unresolved"]))
                continue
            print("   image %s px=%s placed_pt=%s dpi=%s colorspace=%s bits=%s icc=%s depth=%d%s"
                  % (v["name"], v["px"], v["placed_pt"], v["dpi"], v["colorspace"], v["bits"],
                     "present" if v["icc"] else "ABSENT", v["depth"],
                     " ROTATED/SKEWED" if v["rotated_or_skewed"] else ""))
            low = min(d for d in v["dpi"] if d) < 300
            print("     resolution:", "LOW (<300dpi)" if low else "ok (>=300dpi on the placed size)")
            if low:
                flags.append("page %d image %s: %s dpi placed (<300)" % (pi+1, v["name"], min(v["dpi"])))
            if not v["icc"]:
                notes.append("page %d image %s: no embedded ICC (%s)" % (pi+1, v["name"], v["colorspace"][:40]))
        for v in masks:
            if "unresolved" in v:
                notes.append("page %d soft-mask group: %s" % (pi+1, v["unresolved"]))
                continue
            print("   soft-mask group image %s px=%s dpi=%s colorspace=%s (transparency mask, not artwork)"
                  % (v["name"], v["px"], v["dpi"], v["colorspace"]))
            notes.append("page %d: image %s sits in a soft-mask (transparency) group, not counted as artwork"
                         % (pi+1, v["name"]))
        fonts = fonts_in(p.get("/Resources") or {}, r, set())
        if fonts:
            seen_fonts = {}
            for sub, base, e, why, d in fonts:
                key = (sub, base, e, why, d)
                seen_fonts[key] = seen_fonts.get(key, 0) + 1
            print("   fonts: %d reference(s), %d distinct" % (len(fonts), len(seen_fonts)))
            flagged = set()
            for (sub, base, e, why, d), n in sorted(seen_fonts.items(), key=lambda kv: (kv[0][2] != "NO", kv[0][0], kv[0][1])):
                print("     %-8s  embedded=%s  %s%s%s  (%s)"
                      % (sub.lstrip("/"), e, base, " (form)" if d else "",
                         "  x%d refs" % n if n > 1 else "", why))
                if (sub, base) in flagged:
                    continue
                flagged.add((sub, base))
                if e == "NO":
                    tag = ""
                    if sub in ("/Type1", "/TrueType") and base in STD14:
                        tag = " - base-14 name, viewers substitute; not embedded for print"
                    flags.append("page %d font %s: NOT embedded (%s)%s" % (pi+1, base, why, tag))
                elif e == "UNKNOWN":
                    notes.append("page %d font %s: embedding not determined (%s)" % (pi+1, base, why))
            type3 = [k[1] for k in seen_fonts if k[0] == "/Type3"]
            if type3:
                print("     Type3 font(s) present: %d. Glyphs are procedures; images painted inside a"
                      " CharProc are NOT walked by this tool." % len(type3))
                notes.append("page %d: %d Type3 font(s) (%s): glyph procedures not walked for images"
                             % (pi+1, len(type3), ", ".join(sorted(set(type3)))[:60]))
        else:
            print("   fonts: NULL (none in page resources)")
    print(" VERDICT: %d flagged item(s), %d note(s)" % (len(flags), len(notes)))
    for f in flags:
        print("   flag: " + f)
    for n in notes:
        print("   note: " + n)
    print("   scope: page boxes (trim/bleed/crop), placed image dpi (incl. inline BI images), colorspace name,"
          " ICC presence, encryption, form nesting, font subtype and whether each font is embedded.")
    print("   not checked: glyph coverage (which characters a subset font actually contains), Type3 glyph"
          " procedures for embedded images, whether colours are printable (conversion targets, spot"
          " colours, overprint), transparency, whether the design is correct.")


for path in sys.argv[1:]:
    try:
        report(path)
    except Exception as e:
        print("== %s | READ FAILED: %s: %s" % (path, type(e).__name__, str(e)[:160]))
