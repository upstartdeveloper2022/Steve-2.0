/* Steve's face: one AI-generated portrait, animated in the browser.
 * The jaw drops and a mouth interior fills the gap, driven by how loud Steve's
 * voice is. WebGL does the warp; if WebGL is missing, the still photo shows.
 * Used by templates/index.html:  SteveFace.setState("listening"), SteveFace.setLevel(0..1)
 */
(function () {
    "use strict";
    const canvas = document.getElementById("steve-face");
    const still = document.getElementById("steve-face-img");
    const wrap = document.getElementById("steve-face-wrap");
    const caption = document.getElementById("steve-face-caption");
    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // Where things are on the portrait, as fractions of the image (0..1).
    const MOUTH_X = 0.5128;      // centre of the mouth
    const MOUTH_Y = 0.4777;      // the line where the lips meet
    const MAX_OPEN = 0.032;      // how far the jaw drops when fully open

    const CAPTIONS = {idle: "", listening: "Listening", thinking: "Thinking…", speaking: "Speaking"};
    const face = {
        target: 0, current: 0, state: "idle", level: 0, fallbackSpeaking: false, hold: null,
        setLevel(value) { face.level = Math.max(0, Math.min(1, value)); },
        setFallbackSpeaking(on) { face.fallbackSpeaking = !!on; },
        setState(state) {
            face.state = state;
            if (wrap) wrap.dataset.state = state;
            if (caption) caption.textContent = CAPTIONS[state] || "";
        },
        forceOpen(value) { face.hold = value; }          // for testing screenshots
    };
    window.SteveFace = face;

    const VERT = `
        attribute vec2 pos; varying vec2 uv;
        void main() { uv = vec2(pos.x * 0.5 + 0.5, 1.0 - (pos.y * 0.5 + 0.5)); gl_Position = vec4(pos, 0.0, 1.0); }`;
    const FRAG = `
        precision highp float;
        uniform sampler2D tex; uniform float open; varying vec2 uv;
        const float CX = ${MOUTH_X.toFixed(4)};
        const float YL = ${MOUTH_Y.toFixed(4)};
        const float MAXOPEN = ${MAX_OPEN.toFixed(4)};
        void main() {
            float d = open * MAXOPEN;
            // The lower face drops. Right at the lip line only the mouth's own width
            // moves (so no seam shows across the cheeks); lower down, the whole
            // jaw moves; at the neck it fades out, so the head and neck stay put.
            float spread = mix(0.065, 0.17, smoothstep(YL, YL + 0.10, uv.y));
            float wx = exp(-pow((uv.x - CX) / spread, 2.0));
            float below = smoothstep(YL, YL + 0.003, uv.y) * (1.0 - smoothstep(0.575, 0.690, uv.y));
            float dy = d * wx * below;
            vec3 col = texture2D(tex, vec2(uv.x, uv.y - dy)).rgb;
            if (d > 0.004) {
                // the open mouth: dark inside, a hint of upper teeth and tongue
                float A = 0.056 + 0.014 * open;
                float vc = YL + d * 0.5;
                float e = pow((uv.x - CX) / A, 2.0) + pow((uv.y - vc) / (d * 0.5), 2.0);
                float inside = 1.0 - smoothstep(0.78, 1.0, e);
                float t = clamp((uv.y - YL) / d, 0.0, 1.0);
                vec3 mouth = mix(vec3(0.20, 0.06, 0.07), vec3(0.32, 0.10, 0.11), t);
                float tongue = smoothstep(0.45, 1.0, t) * (1.0 - smoothstep(0.0, 1.0, abs(uv.x - CX) / A));
                mouth = mix(mouth, vec3(0.58, 0.27, 0.28), tongue * 0.75);
                float teethBand = (1.0 - smoothstep(0.10, 0.26, t)) * (1.0 - smoothstep(0.55, 0.95, abs(uv.x - CX) / A));
                mouth = mix(mouth, vec3(0.80, 0.76, 0.70), clamp(teethBand, 0.0, 1.0) * 0.85 * smoothstep(0.25, 0.55, open));
                mouth *= mix(0.55, 1.0, 1.0 - smoothstep(0.35, 1.0, e));   // darker toward the lips: depth
                col = mix(col, mouth, inside);
            }
            gl_FragColor = vec4(col, 1.0);
        }`;

    let gl = null, openLocation = null;

    function compile(type, source) {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
        return shader;
    }

    function startGL(image) {
        gl = canvas.getContext("webgl", {antialias: true, premultipliedAlpha: false});
        if (!gl) throw new Error("no webgl");
        const program = gl.createProgram();
        gl.attachShader(program, compile(gl.VERTEX_SHADER, VERT));
        gl.attachShader(program, compile(gl.FRAGMENT_SHADER, FRAG));
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error("link failed");
        gl.useProgram(program);
        const buffer = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        const position = gl.getAttribLocation(program, "pos");
        gl.enableVertexAttribArray(position);
        gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
        const texture = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, image);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        gl.uniform1i(gl.getUniformLocation(program, "tex"), 0);
        openLocation = gl.getUniformLocation(program, "open");
        gl.viewport(0, 0, canvas.width, canvas.height);
    }

    function frame(now) {
        const seconds = now / 1000;
        let target;
        if (face.hold !== null) target = face.hold;
        else if (face.fallbackSpeaking) target = 0.22 + 0.5 * Math.abs(Math.sin(seconds * 9) * Math.sin(seconds * 3.3));
        else target = face.level;
        // quick to open, a little slower to close: that reads as speech
        face.current += (target - face.current) * (target > face.current ? 0.55 : 0.30);
        if (face.current < 0.01) face.current = 0;
        gl.uniform1f(openLocation, face.current);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        if (!reduceMotion && wrap) {
            const bob = Math.sin(seconds * 1.1) * 1.2 + face.current * 1.5;
            const tilt = Math.sin(seconds * 0.6) * 0.35;
            canvas.style.transform = `translateY(${bob.toFixed(2)}px) rotate(${tilt.toFixed(2)}deg)`;
        }
        requestAnimationFrame(frame);
    }

    const image = new Image();
    image.onload = function () {
        try {
            startGL(image);
            canvas.hidden = false;
            if (still) still.hidden = true;
            requestAnimationFrame(frame);
        } catch (error) {
            console.warn("Steve's face is showing as a still photo:", error.message);
        }
    };
    image.src = still ? still.getAttribute("src") : "/static/steve/steve_face.jpg";
    face.setState("idle");
})();
