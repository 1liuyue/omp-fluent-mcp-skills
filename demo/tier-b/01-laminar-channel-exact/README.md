# Tier B01：2D 平行板层流解析解验收案（`01-laminar-channel-exact`）

- **定位**：v1.0 基础数值精度验收案，计算代价低且具有精确解析解。
- **物理假设**：不可压缩牛顿流体、恒物性、充分发展平行板层流（板间距 $H = 0.02\ \mathrm{m}$，长度 $L = 1.0\ \mathrm{m}$，平均入口速度 $\bar{U} = 0.05\ \mathrm{m/s}$，$\rho = 1.0\ \mathrm{kg/m^3}$，$\mu = 1.0\times 10^{-3}\ \mathrm{Pa\cdot s}$，$Re_H = 1.0$）。
- **解析解**：
  $$u(y) = \frac{3}{2}\bar{U}\left[1 - \left(\frac{2y}{H}\right)^2\right], \quad \frac{u_{\max}}{\bar{U}} = 1.5, \quad \left|\frac{\mathrm{d}p}{\mathrm{d}x}\right| = \frac{12\mu\bar{U}}{H^2}$$
- **运行输出**：所有实算文件一律落盘于 `demo/.runs/tier-b/01-laminar-channel-exact/`。
