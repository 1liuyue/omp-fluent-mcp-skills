"""FreeCADCmd test driver, run with runpy in an isolated fixture directory."""
from pathlib import Path
import json
import os

if __name__ == "__main__":
    import FreeCAD as App
    import Part

    V = App.Vector
    box = Part.makeBox
    base = box(60, 60, 40)

def tube(y=30, start=0, length=60, radius=6):
    return Part.makeCylinder(radius, length, V(start,y,20), V(1,0,0))

def cross(start):
    return Part.makeCylinder(5, 60-start, V(30,start,20), V(0,1,0))

def chamber(y):
    return box(30,12,20,V(15,y,10))

def specimens():
    a = tube()
    insert = box(5,4,3,V(25,28,18))
    yield 'G01', [a], []
    yield 'G02', [a.fuse(cross(30)).removeSplitter()], []
    yield 'G03', [a.fuse(cross(0)).removeSplitter()], []
    yield 'G04', [tube(15),tube(45)], []
    yield 'G05', [tube(10),a,tube(50)], []
    yield 'G06', [tube(length=25).fuse(tube(start=25,length=35,radius=9)).removeSplitter()], []
    yield 'G07', [chamber(24)], []
    yield 'G08', [chamber(6), chamber(42)], []
    yield 'G09', [tube(12), chamber(42)], []
    yield 'G10', [a], [insert]
    yield 'G11', [chamber(24)], [insert, Part.makeSphere(3,V(39,30,20))]
    yield 'G12', [tube(15),tube(45,length=23)], []
    yield 'G13', [tube(14).fuse(box(8,32,8,V(26,14,16))).fuse(tube(46,start=30,length=30)).removeSplitter()], []

def supports():
    duct = box(60, 18, 16, V(0, 9, 12))
    post = Part.makeCylinder(3, 16, V(21, 18, 12))
    rib = box(9, 2, 16, V(12, 14, 12)).fuse(box(2, 9, 16, V(12, 14, 12))).removeSplitter()
    branch = duct.fuse(box(10, 37, 16, V(36, 23, 12))).removeSplitter()
    enlarged = duct.fuse(box(25, 26, 24, V(35, 5, 8))).removeSplitter()
    attached = duct.cut(post)
    inserts = [box(3, 4, 5, V(32, 14, 17)), box(3, 4, 5, V(43, 18, 16))]
    yield "S1", [box(44, 18, 16, V(8, 9, 12)).cut(post)], []
    yield "S2", [attached], []
    yield "S3", [branch.cut(rib)], []
    yield "S4", [attached], inserts
    yield "S5", [attached, tube(47)], []
    yield "S6", [enlarged.cut(post)], []
    yield "S7", [duct, chamber(33), chamber(46)], inserts


def interferences():
    stock = base.cut(box(60, 18, 16, V(0, 9, 12)))
    yield "partial_plug", Part.makeCompound([stock, box(4, 5, 8, V(-2, 10, 14))])
    yield "full_plug", Part.makeCompound([stock, box(4, 18, 16, V(-4, 9, 12))])
    yield "coplanar", Part.makeCompound([stock, box(3, 6, 7, V(0, 16, 15))])
    yield "tangent", Part.makeCompound([stock, Part.makeSphere(3, V(3, 18, 20))])
    yield "joined_plug", Part.makeCompound([stock, box(4, 25, 26, V(-4, 5, 6))])


ROTATED = {'G02', 'G04', 'G06', 'G10', 'S2', 'S3', 'S6'}


def generate():
    print(App.Version(),flush=True)
    for name, voids, inserts in [*specimens(), *supports()]:
        material = base.cut(voids)
        shape = Part.makeCompound([material]+inserts) if inserts else material
        shape.exportStep(name+'.step')
        if name in ROTATED:
            transform(shape).exportStep(name+'R.step')
        if name in ('G01','G04'):
            for unit,scale in [('M',1000),('IN',25.4)]:
                small = shape.copy()
                small.scale(1/scale)
                path = Path(name+unit+'.step')
                small.exportStep(str(path))
                data = path.read_text()
                old = 'SI_UNIT(.MILLI.,.METRE.)'
                assert old in data
                if unit == 'M':
                    data = data.replace(old,'SI_UNIT($,.METRE.)')
                else:
                    data = data.replace('LENGTH_UNIT() NAMED_UNIT(*) '+old,
                                        "CONVERSION_BASED_UNIT('INCH',#900001) LENGTH_UNIT() NAMED_UNIT(#900002)")
                    data = data.replace('ENDSEC;\nEND-ISO',"""#900001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#900003);
#900002 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);
#900003 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
ENDSEC;
END-ISO""")
                path.write_text(data)
    for key, shape in interferences():
        shape.exportStep(key+'.step')
    for key,shape in dict(solid=base,open=base.Faces[0],
            overlap=Part.makeCompound([base,box(8,8,8,V(58,58,38))]),
            edge=Part.makeCompound([base,box(8,8,8,V(60,60,30))]),
            partial=Part.makeCompound([base.cut(tube()),box(4,4,4,V(-2,28,18))]),
            compound=base.cut(tube()).fuse(Part.makeCylinder(2,60,V(0,30,20),V(1,0,0))).fuse(box(5,10,2,V(25,30,19))).removeSplitter(),
            contact=Part.makeCompound([box(30,60,40).cut(tube()),box(30,60,40,V(30,0,0)).cut(tube())])).items():
        shape.exportStep(key+'.step')
    Path('unknown.step').write_text(Path('G01.step').read_text().replace('.MILLI.','.MICRO.'))
    Path('generated').write_text(str(App.Version()))

def transform(shape):
    result=shape.copy()
    result.rotate(V(),V(1,2,3),37)
    result.translate(V(97,-50,23))
    return result


def references():
    for name, voids, inserts in [*specimens(), *supports()]:
        expected = []
        for tool in voids:
            solid, = (tool.cut(inserts) if inserts else tool).Solids
            expected.append(solid)
        yield name, base, expected, inserts
        if name in ROTATED:
            yield name+'R', transform(base), list(map(transform, expected)), list(map(transform, inserts))
        if name in ('G01','G04'):
            for suffix in ('M', 'IN'):
                yield name+suffix, base, expected, inserts
    for key in ('inch', 'm', 'mm'):
        if Path(key+'.step').exists():
            yield key, box(76.2,25.4,12.7), [box(76.2,12.7,6.35,V(0,6.35,3.175))], []


def compare(actual, expected, host, inserts, item):
    # Caps are faces of the original cutting tools on the outside of the stock.
    caps = [f for f in expected.Faces if f.common(host.OuterShell).Area > 0]
    wall = expected.Area - sum(f.Area for f in caps)
    volume = expected.Volume
    xor = (actual.cut(expected).Volume + expected.cut(actual).Volume) / volume
    gaps = [abs(actual.Volume / volume - 1), abs(item["volume_m3"] * 1e9 / volume - 1)]
    errors = [abs(item["wall_area_m2"] * 1e6 / wall - 1)]
    assert len(caps) == item["opening_count"] == len(item["openings"])
    assert item["kind"] == ("sealed_cavity" if not caps else
                            "single_opening_pocket" if len(caps) == 1 else "through_passage")
    port_evidence = []
    for face in caps:
        centre = face.CenterOfMass
        opening, = [p for p in item["openings"] if (V(p["centroid_m"])*1000-centre).Length < 1e-6]
        assert V(opening["outward_normal"]).dot(face.normalAt(0,0)) >= 1-1e-8
        errors.append(abs(opening["area_m2"] * 1e6 / face.Area - 1))
        port_evidence.append(dict(id=opening["id"], area_mm2=face.Area, centre_mm=list(centre)))
    assert len(item["obstacles"]) == len(inserts)
    for insert in inserts:
        obstacle, = [o for o in item["obstacles"] if (V(o["centroid_m"])*1000-insert.CenterOfMass).Length < 1e-6]
        errors.append(abs(obstacle["area_m2"] * 1e6 / insert.Area - 1))
        assert actual.common(insert).Volume == 0
    witness = V(item["witness"]["point_m"])*1000
    assert expected.isInside(witness, 1e-7, False)
    assert len(actual.Solids) == 1 and actual.isClosed() and actual.isValid()
    return dict(volume_mm3=volume, wall_mm2=wall, ports=port_evidence, region=item["region"],
                inserts=len(inserts), centroid_mm=list(expected.CenterOfMass), xor_ratio=xor,
                volume_error=max(gaps), area_error=max(errors))


def verify():
    import runpy
    native = runpy.run_path(str(Path(os.environ["SRC"])/"omp_platform/geometry/_native_domains.py"))
    results = {}
    for name, host, expected, inserts in references():
        path = Path(name+".step")
        shapes = native["extract_domains"](Part.read(str(path)))[2]
        record = json.loads(Path("new"+name+".out").read_bytes())
        candidates = record["candidates"]
        assert len(shapes) == len(expected) == len(candidates)
        results[name] = []
        for ref in expected:
            actual, = [s for s in shapes if s.common(ref).Volume > ref.Volume/2]
            item, = [c for c in candidates if ref.isInside(V(c["witness"]["point_m"])*1000, 1e-7, False)]
            local = [obj for obj in inserts if ref.common(obj.OuterShell).Area > 0]
            result = compare(actual, ref, host, local, item)
            if name.startswith("S"):
                # Reclassify each native face against the original stock and
                # insert surfaces. This also checks that supports stay walls.
                assert len(actual.Faces) == len(item["faces"])
                for f, entry in zip(actual.Faces, item["faces"]):
                    exterior = f.common(host.OuterShell).Area
                    inserted = any(f.common(obj.OuterShell).Area > 0 for obj in local)
                    kind = "opening" if exterior else "obstacle_wall" if inserted else "wall"
                    assert entry["kind"] == kind
                    assert abs(entry["covered_m2"] * 1e6 / f.Area - 1) <= 1e-8
                    assert abs(f.common(ref).Area / f.Area - 1) <= 1e-6
                result.update(wall_faces=sum(f["kind"] == "wall" for f in item["faces"]),
                              obstacle_faces=sum(f["kind"] == "obstacle_wall" for f in item["faces"]))
            results[name].append(result)
        print("CHECK", name, results[name], flush=True)
    Path("truth.json").write_text(json.dumps(results, indent=2))
    assert all(0 <= item[k] <= 1e-6 for rows in results.values() for item in rows
               for k in ("volume_error","area_error","xor_ratio"))
    print("NATIVE_CHECKS_PASSED", flush=True)


if __name__ == "__main__":
    if os.environ.get("SRC"):
        verify()
    elif os.environ.get("OMP_GENERATE_FIXTURES") == "1" and not any(Path.cwd().glob("*.step")):
        generate()
