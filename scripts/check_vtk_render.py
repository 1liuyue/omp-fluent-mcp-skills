"""Check the actual VTK render window and pixels before running the full suite."""
import argparse
import os


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", help="Required vtkRenderWindow subclass")
    args = parser.parse_args()
    import numpy as np
    import pyvista as pv
    import vtk

    print(f"PyVista {pv.__version__}, VTK {vtk.vtkVersion.GetVTKVersion()}, "
          f"requested {os.environ.get('VTK_DEFAULT_OPENGL_WINDOW', 'auto')}", flush=True)
    plotter = pv.Plotter(off_screen=True, window_size=(96, 96))
    try:
        backend = plotter.render_window.GetClassName()
        print(f"VTK backend {backend}", flush=True)
        if args.expect and backend != args.expect:
            raise SystemExit(f"Expected {args.expect}, got {backend}")
        plotter.set_background("black")
        plotter.add_mesh(pv.Sphere(), color="white", lighting=False)
        plotter.reset_camera()
        frame = plotter.screenshot(return_img=True, transparent_background=False)
        if frame is None or frame.shape[:2] != (96, 96) or np.ptp(frame[:, :, :3]) < 100:
            raise SystemExit("Missing, incorrectly sized or blank off-screen frame")
        print("Off-screen rendering verified", flush=True)
    finally:
        plotter.close()


if __name__ == "__main__":
    main()
