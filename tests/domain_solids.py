"""Construct fresh material specimens in the isolated FreeCADCmd test home."""
import json
from pathlib import Path


import FreeCAD as App
import Part

v = App.Vector
box = Part.makeBox
stock = box(60, 60, 40)
duct = box(60, 16, 16, v(0, 22, 12))
insert = box(5, 5, 5, v(20, 26, 16))
second = box(5, 5, 5, v(37, 29, 18))
pipe = Part.makeCylinder(6, 60, v(0, 30, 20), v(1, 0, 0))
truth = {}


def save(name, tools, inserts=(), change=lambda x: x):
    shell = stock.cut(tools)
    body = Part.makeCompound([shell, *inserts]) if inserts else shell
    change(body).exportStep(name + ".step")
    truth[name] = []
    for tool in tools:
        fluid, = change(tool.cut(inserts) if inserts else tool).Solids
        truth[name].append(dict(volume=fluid.Volume*1e-9, centroid=[a*.001 for a in fluid.CenterOfMass],
                                area=fluid.Area*1e-6, obstacles=len(inserts)))


save("rect", [duct])
save("pipe", [pipe])
for name, y in (("tee", 30), ("cross", 0)):
    save(name, [duct.fuse(box(16, 60-y, 16, v(22, y, 12))).removeSplitter()])
save("expand", [duct.fuse(box(30, 24, 24, v(30, 18, 8))).removeSplitter()])
save("elbow", [box(36, 16, 16, v(0, 22, 12)).fuse(box(16, 38, 16, v(20, 22, 12))).removeSplitter()])
save("support", [duct.cut(box(6, 6, 16, v(32, 27, 12)))])
save("insert", [duct], [insert])
save("double", [duct], [insert, second])
save("closed", [box(44, 16, 16, v(8, 22, 12))], [insert])
save("pair", [box(60, 12, 16, v(0, y, 12)) for y in (8, 40)])
save("fork", [box(30, 36, 16, v(15, 12, 12)).fuse(
    [box(20, 10, 16, v(x, y, 12)) for x, y in ((0,25), (40,12), (40,38))]).removeSplitter()])


def moved(s):
    copy = s.copy()
    copy.rotate(v(), v(2, 3, 1), 27)
    copy.translate(v(4500, -1300, 720))
    return copy


save("moved", [duct], change=moved)
save("tilted", [pipe], change=moved)
save("reordered", [duct], change=lambda s: Part.makeSolid(Part.makeShell(s.Faces[::-1])))
for name, factor in (("metres", 1000), ("inches", 25.4)):
    small = stock.cut(pipe)
    small.scale(1/factor)
    path = Path(name+".step")
    small.exportStep(str(path))
    data = path.read_text()
    old = "SI_UNIT(.MILLI.,.METRE.)"
    if name == "metres":
        data = data.replace(old, "SI_UNIT($,.METRE.)")
    else:
        data = data.replace("LENGTH_UNIT() NAMED_UNIT(*) "+old,
                            "CONVERSION_BASED_UNIT('INCH',#900001) LENGTH_UNIT() NAMED_UNIT(#900002)")
        data = data.replace("ENDSEC;\nEND-ISO", """#900001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#900003);
#900002 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);
#900003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
ENDSEC;
END-ISO""")
    path.write_text(data)
    truth[name] = truth["pipe"]
Path("truth.json").write_text(json.dumps(truth))
stock.exportStep("solid.step")
save("sealed", [Part.makeCylinder(6, 44, v(8, 30, 20), v(1, 0, 0))])
Path("sealed.json").write_text(json.dumps(truth["sealed"][0]))
print(App.Version(), flush=True)
