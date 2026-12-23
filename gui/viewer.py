# SPDX-License-Identifier: GPL-2.0-or-later
"""The preview: a small OpenGL 3.3 model viewer and an image viewer."""
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QImage, QMatrix4x4, QOffscreenSurface, QOpenGLContext, QPainter, QPixmap, QRadialGradient,
                           QSurfaceFormat, QVector3D)
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture,
                              QOpenGLVertexArrayObject)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

BACK = '#1b1e23'
GL_DEPTH_TEST, GL_BLEND, GL_TRIANGLES, GL_LINES, GL_FLOAT = 0x0B71, 0x0BE2, 4, 1, 0x1406
GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_CLEAR = 0x0302, 0x0303, 0x4100

VERTEX = '''#version 330 core
in vec3 pos; in vec3 nrm; in vec2 uv;
uniform mat4 mvp;
out vec3 n; out vec2 t; out vec3 p;
void main() { n = nrm; t = uv; p = pos; gl_Position = mvp * vec4(pos, 1.0); }
'''
FRAGMENT = '''#version 330 core
in vec3 n; in vec2 t; in vec3 p;
uniform sampler2D image; uniform int mode;      // 0 clay, 1 textured, 2 textured with cut-out, 3 textured and see-through
uniform vec3 factor; uniform vec3 eye;
out vec4 color;
void main() {
    vec4 c = vec4(0.40, 0.42, 0.45, 1.0);
    if (mode > 0) { c = texture(image, t); c.rgb = pow(c.rgb, vec3(2.2)) * factor; }
    if (mode == 2) { if (c.a < 0.3) discard; c.a = 1.0; }
    if (mode == 3) { if (c.a >= 0.9 || c.a < 0.01) discard; }   // the see-through rest, after
    if (mode == 4) { if (c.a < 0.9) discard; }                  // the solid pixels of such a material
    if (mode < 2) c.a = 1.0;
    vec3 view = normalize(eye - p);
    vec3 m = length(n) > 0.001 ? normalize(n) : normalize(cross(dFdx(p), dFdy(p)));
    if (dot(m, view) < 0.0) m = -m;
    vec3 key = normalize(view + vec3(0.0, 0.55, 0.0) + 0.6 * cross(vec3(0.0, 1.0, 0.0), view));
    float light = 0.95 * max(dot(m, key), 0.0) + 0.30 * max(dot(m, view), 0.0) + 0.28 + 0.14 * m.y;
    float shine = 0.05 * pow(max(dot(m, normalize(key + view)), 0.0), 24.0);
    color = vec4(pow(c.rgb * light + shine, vec3(1.0 / 2.2)), c.a);
}
'''
LINE_VERTEX = '''#version 330 core
in vec3 pos; uniform mat4 mvp; out vec3 p;
void main() { p = pos; gl_Position = mvp * vec4(pos, 1.0); }
'''
LINE_FRAGMENT = '''#version 330 core
in vec3 p; uniform float reach; out vec4 color;
void main() { color = vec4(0.62, 0.68, 0.76, 0.22 * clamp(1.0 - length(p.xz) / reach, 0.0, 1.0)); }
'''


def surface_format():
    f = QSurfaceFormat()
    # (said outright: on Wayland with NVIDIA's driver Qt would otherwise ask for OpenGL ES, and get nothing)
    f.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    f.setVersion(3, 3)
    f.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    f.setDepthBufferSize(24)
    f.setSamples(4)
    return f


def mostly_clear(images, number):
    return number is None or float((images[number][::8, ::8, 3] > 128).mean()) < 0.5


BACK_VERTEX = '''#version 330 core
in vec3 pos; out vec2 p;
void main() { p = pos.xy; gl_Position = vec4(pos.xy, 0.0, 1.0); }
'''
BACK_FRAGMENT = '''#version 330 core
in vec2 p; out vec4 color;
void main() {
    float d = length((p - vec2(0.0, 0.10)) * vec2(0.85, 0.75));
    vec3 c = mix(vec3(0.215, 0.235, 0.265), vec3(0.082, 0.090, 0.106), smoothstep(0.0, 1.25, d));
    c += (fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5) / 255.0;     // (no banding)
    color = vec4(c, 1.0);
}
'''


class Scene:
    """What is drawn, for one OpenGL context: used by the big view and for the small pictures in the list."""

    def __init__(self, parent):
        self.parent, self.error = parent, ''
        self.draws, self.images, self.model, self.grid, self.reach = [], [], None, None, 1.0

        def program(v, f):
            p = QOpenGLShaderProgram(parent)
            ok = p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, v) and \
                p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, f)
            for i, name in enumerate(('pos', 'nrm', 'uv')):
                p.bindAttributeLocation(name, i)
            if not ok or not p.link():
                self.error = 'The 3D preview needs OpenGL 3.3: ' + p.log()[:300]
            return p
        self.program, self.lines = program(VERTEX, FRAGMENT), program(LINE_VERTEX, LINE_FRAGMENT)
        self.back = program(BACK_VERTEX, BACK_FRAGMENT)
        self.screen = None if self.error else self.buffer(np.array([[-1, -1, 0], [3, -1, 0], [-1, 3, 0]], 'f'), (3,))

    def buffer(self, data, widths):
        vao = QOpenGLVertexArrayObject(self.parent)
        vao.create()
        vao.bind()
        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        raw = data.astype('<f4').tobytes()
        vbo.allocate(raw, len(raw))
        self.program.bind()
        at = 0
        for i, w in enumerate(widths):
            self.program.enableAttributeArray(i)
            self.program.setAttributeBuffer(i, GL_FLOAT, at * 4, w, sum(widths) * 4)
            at += w
        vao.release()
        vbo.release()
        return vao, vbo, len(data)

    def clear(self):
        for d in self.draws:
            d[0][0].destroy()
            d[0][1].destroy()
        for t in self.images:
            t.destroy()
        if self.grid:
            self.grid[0].destroy()
            self.grid[1].destroy()
        self.draws, self.images, self.grid = [], [], None

    def upload(self, model, floor=None):
        """floor: (centre, radius, height) to draw a grid."""
        self.clear()
        self.model = model
        for im in model['images']:
            h, w = im.shape[:2]
            q = QImage(im.tobytes(), w, h, w * 4, QImage.Format.Format_RGBA8888)
            t = QOpenGLTexture(q, QOpenGLTexture.MipMapGeneration.GenerateMipMaps)
            t.setMinMagFilters(QOpenGLTexture.Filter.LinearMipMapLinear, QOpenGLTexture.Filter.Linear)
            t.setMaximumAnisotropy(8)
            t.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
            self.images.append(t)
        order = {'solid': 0, 'mask': 1, 'blend': 2}
        for p in sorted(model['parts'], key=lambda p: order[p['mode']]):
            self.draws.append((self.buffer(p['data'], (3, 3, 2)), p['image'], p['factor'], p['mode']))
        if model['parts'] and floor:
            center, radius, height = floor
            r = radius * 3
            step = 10 ** math.floor(math.log10(max(r, 1e-3))) / 2
            n = int(r / step) + 1
            a = np.arange(-n, n + 1) * step
            seg = np.linspace(-n * step, n * step, 25)
            pts = np.array([(x, z0, x, z1) for x in a for z0, z1 in zip(seg, seg[1:])], 'f').reshape(-1, 2)
            both = np.concatenate([pts, pts[:, ::-1]])
            y = np.full(len(both), height, 'f')
            self.grid = self.buffer(np.stack([both[:, 0] + center.x(), y, both[:, 1] + center.z()], 1), (3,))
            self.reach = n * step

    def draw(self, f, mvp, eye, textured=True, backdrop=True):
        c = QColor(BACK) if backdrop else QColor(0, 0, 0, 0)
        f.glClearColor(c.redF(), c.greenF(), c.blueF(), c.alphaF())
        f.glClear(GL_CLEAR)
        if self.error:
            return
        if backdrop:
            f.glDisable(GL_DEPTH_TEST)
            self.back.bind()
            self.screen[0].bind()
            f.glDrawArrays(GL_TRIANGLES, 0, 3)
            self.screen[0].release()
        if not self.draws:
            return
        f.glEnable(GL_DEPTH_TEST)
        f.glEnable(GL_BLEND)
        f.glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, 1, GL_ONE_MINUS_SRC_ALPHA)
        p = self.program
        p.bind()
        p.setUniformValue('mvp', mvp)
        p.setUniformValue('eye', eye)
        p.setUniformValue1i('image', 0)
        passes = [(d, {'solid': 1, 'mask': 2, 'blend': 4}[d[3]]) for d in self.draws]
        passes += [(d, 3) for d in self.draws if d[3] == 'blend']
        for ((vao, _vbo, count), image, factor, mode), number in passes:
            shown = textured and image is not None
            if not textured and mode == 'blend':
                if number == 3 or mostly_clear(self.model['images'], image):
                    continue                               # (eye shine and the like would hide what is below)
            p.setUniformValue1i('mode', number if shown else 0)
            p.setUniformValue('factor', QVector3D(*factor))
            if shown:
                self.images[image].bind(0)
            f.glDepthMask(0 if number == 3 else 1)
            vao.bind()
            f.glDrawArrays(GL_TRIANGLES, 0, count)
            vao.release()
        f.glDepthMask(1)
        if self.grid and backdrop:
            self.lines.bind()
            self.lines.setUniformValue('mvp', mvp)
            self.lines.setUniformValue1f('reach', self.reach)
            self.grid[0].bind()
            f.glDrawArrays(GL_LINES, 0, self.grid[2])
            self.grid[0].release()
        f.glDisable(GL_BLEND)
        f.glDisable(GL_DEPTH_TEST)


class Camera:
    """Looks at a model from the front, far enough away to see all of it."""

    def __init__(self):
        self.center, self.half, self.radius, self.floor = QVector3D(0, 1, 0), (1, 1, 1), 1.0, 0.0
        self.reset()

    def reset(self):
        self.yaw, self.pitch, self.zoom, self.shift = 0.0, 4.0, 1.0, QVector3D(0, 0, 0)

    def fit(self, model):
        if model['parts']:
            pts = np.concatenate([p['data'][:, :3] for p in model['parts']])
            lo, hi = pts.min(0), pts.max(0)
            self.center = QVector3D(*map(float, (lo + hi) / 2))
            self.half = [float(x) / 2 for x in hi - lo]
            self.radius, self.floor = max(float(np.linalg.norm(hi - lo)) / 2, 0.01), float(lo[1])

    def head(self):
        """For a small picture of a person: the upper part only."""
        hx, hy, hz = self.half
        self.center = self.center + QVector3D(0, hy * 0.62, 0)
        self.half = (min(hx, hy * 0.33), hy * 0.36, min(hz, hy * 0.2))

    def matrices(self, w, h, margin=1.12):
        fov = 30.0
        half = math.tan(math.radians(fov / 2))
        hx, hy, hz = self.half
        fit = max(hy / half, max(hx, hz) / half * h / w) * margin + max(hx, hz) * 0.6
        dist = max(fit, 0.02) / self.zoom
        a, b = math.radians(self.yaw), math.radians(self.pitch)
        away = QVector3D(math.sin(a) * math.cos(b), math.sin(b), math.cos(a) * math.cos(b))
        target = self.center + self.shift
        eye = target + away * dist
        proj, view = QMatrix4x4(), QMatrix4x4()
        proj.perspective(fov, w / h, max(dist / 200, self.radius / 500), dist + self.radius * 12)
        view.lookAt(eye, target, QVector3D(0, 1, 0))
        return proj * view, eye, view, dist * half * 2 / h


class ModelView(QOpenGLWidget):
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFormat(surface_format())
        self.setMinimumSize(200, 200)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.model, self.fresh, self.textured, self.scene, self.last = None, False, True, None, QPointF()
        self.camera = Camera()
        self.spin = QTimer(self)
        self.spin.setInterval(16)
        self.spin.timeout.connect(self.turn)

    def turn(self):
        self.camera.yaw = (self.camera.yaw + 0.5) % 360
        self.update()

    def set_spin(self, on):
        self.spin.start() if on else self.spin.stop()

    def reset_view(self):
        self.camera.reset()
        self.update()

    def set_model(self, model, keep_view=False):
        """model: Library.model()'s result, or None."""
        self.model, self.fresh = model or {'parts': [], 'images': []}, True
        old = self.camera.half[1]
        if not keep_view:
            self.camera.reset()
        if not keep_view or abs(max(old, 1e-6)) < 1e-5 or model and model['parts']:
            self.camera.fit(self.model)
        self.update()

    def set_textured(self, on):
        self.textured = on
        self.update()

    def initializeGL(self):
        self.scene = Scene(self)
        if self.scene.error:
            self.failed.emit(self.scene.error)
        self.fresh = self.model is not None                # (also after a new context, e.g. on another screen)
        self.context().aboutToBeDestroyed.connect(self.release)

    def release(self):
        if self.context() is None or self.scene is None:
            return
        self.makeCurrent()
        self.scene.clear()
        self.doneCurrent()

    def paintGL(self):
        if self.fresh and not self.scene.error:
            self.fresh = False
            self.scene.upload(self.model, (self.camera.center, self.camera.radius, self.camera.floor))
        mvp, eye, _, _ = self.camera.matrices(max(self.width(), 1), max(self.height(), 1))
        self.scene.draw(self.context().functions(), mvp, eye, self.textured)

    def mousePressEvent(self, e):
        self.last = e.position()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, _e):
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseMoveEvent(self, e):
        d = e.position() - self.last
        self.last = e.position()
        c = self.camera
        if e.buttons() & Qt.MouseButton.LeftButton and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            c.yaw -= d.x() * 0.4
            c.pitch = max(-89.0, min(89.0, c.pitch + d.y() * 0.4))
        else:
            _, _, view, unit = c.matrices(max(self.width(), 1), max(self.height(), 1))
            right = QVector3D(view.row(0).x(), view.row(0).y(), view.row(0).z())
            up = QVector3D(view.row(1).x(), view.row(1).y(), view.row(1).z())
            c.shift += right * (-d.x() * unit) + up * (d.y() * unit)
        self.update()

    def wheelEvent(self, e):
        self.camera.zoom = max(0.2, min(40.0, self.camera.zoom * 1.0015 ** e.angleDelta().y()))
        self.update()

    def mouseDoubleClickEvent(self, _e):
        self.reset_view()


class Snapshots:
    """Small pictures of models, drawn out of sight."""

    def __init__(self, size):
        self.size, self.scene = size, None
        self.context, self.surface = QOpenGLContext(), QOffscreenSurface()
        self.context.setFormat(surface_format())
        self.ok = self.context.create()
        self.surface.setFormat(self.context.format())
        self.surface.create()

    def take(self, model, person):
        if not self.ok or not self.context.makeCurrent(self.surface):
            return None
        try:
            if self.scene is None:
                self.scene = Scene(self.context)
            if self.scene.error:
                self.ok = False
                return None
            f = self.context.functions()
            fmt = QOpenGLFramebufferObjectFormat()
            fmt.setSamples(4)
            fmt.setAttachment(QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
            target = QOpenGLFramebufferObject(QSize(self.size, self.size), fmt)
            target.bind()
            f.glViewport(0, 0, self.size, self.size)
            camera = Camera()
            camera.fit(model)
            camera.yaw, camera.pitch = 24.0, 6.0 if person else 16.0
            if person and camera.half[1] > 0.6:
                camera.head()
            self.scene.upload(model)
            mvp, eye, _, _ = camera.matrices(self.size, self.size, 1.0 if person else 1.1)
            self.scene.draw(f, mvp, eye, True, False)
            self.scene.clear()
            image = target.toImage()
            target.release()
            return image
        finally:
            self.context.doneCurrent()

    def close(self):
        if self.scene and self.context.makeCurrent(self.surface):
            self.scene.clear()
            self.context.doneCurrent()


class ImageView(QWidget):
    """A texture, fitted; wheel zooms at the pointer, dragging moves, double-click fits again."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(200, 200)
        self.pix = None
        self.zoom, self.off = 1.0, QPointF(0, 0)

    def set_image(self, rgba):
        if rgba is None:
            self.pix = None
        else:
            h, w = rgba.shape[:2]
            self.pix = QPixmap.fromImage(QImage(rgba.tobytes(), w, h, w * 4, QImage.Format.Format_RGBA8888))
        self.zoom, self.off = 1.0, QPointF(0, 0)
        self.update()

    def area(self):
        w, h = self.pix.width(), self.pix.height()
        k = min((self.width() - 80) / w, (self.height() - 150) / h) * self.zoom
        c = QPointF(self.width() / 2, self.height() / 2) + self.off
        return QRectF(c.x() - w * k / 2, c.y() - h * k / 2, w * k, h * k)

    def paintEvent(self, _e):
        p = QPainter(self)
        g = QRadialGradient(self.width() / 2, self.height() * 0.45, max(self.width(), self.height()) * 0.7)
        g.setColorAt(0, QColor('#373c44'))
        g.setColorAt(1, QColor('#15171b'))
        p.fillRect(self.rect(), g)
        if not self.pix:
            return
        r = self.area()
        clip = r.intersected(QRectF(self.rect()))
        if self.pix.hasAlphaChannel():
            p.setClipRect(clip)
            n = 12
            for y in range(int(clip.top()) // n, int(clip.bottom()) // n + 1):
                for x in range(int(clip.left()) // n, int(clip.right()) // n + 1):
                    p.fillRect(x * n, y * n, n, n, QColor('#4b515b' if (x + y) % 2 else '#3e434c'))
            p.setClipping(False)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, r.width() < self.pix.width() * 3)
        p.drawPixmap(r, self.pix, QRectF(self.pix.rect()))

    def wheelEvent(self, e):
        if not self.pix:
            return
        k = 1.0015 ** e.angleDelta().y()
        new = max(1.0, min(60.0, self.zoom * k))
        k = new / self.zoom
        c = QPointF(self.width() / 2, self.height() / 2)
        d = e.position() - c - self.off
        self.off += d * (1 - k)
        self.zoom = new
        if new == 1.0:
            self.off = QPointF(0, 0)
        self.update()

    def mousePressEvent(self, e):
        self.last = e.position()

    def mouseMoveEvent(self, e):
        self.off += e.position() - self.last
        self.last = e.position()
        self.update()

    def mouseDoubleClickEvent(self, _e):
        self.zoom, self.off = 1.0, QPointF(0, 0)
        self.update()
