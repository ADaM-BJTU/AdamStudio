// Adapted from the supplied energy-orb shader, with a transparent rim for Studio panels.
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying vec2 uv;
uniform float time, energy, pulse;
uniform vec3 base, glow;

void main() {
  vec2 p = uv * 1.055;
  float r = length(p);
  if (r > 1.02) { gl_FragColor = vec4(0.); return; }
  float z = sqrt(max(0., 1. - r*r));
  float t = time;
  float turn = .32*sin(.81*t) + .19*cos(1.33*t);
  p = mat2(cos(turn), sin(turn), -sin(turn), cos(turn)) * p;
  float x = p.x, y = p.y;
  float wave = .29*sin(3.1*x + 1.25*sin(t) + .8*z) + .14*cos(4.*x - 1.5*t + z);
  float center = wave*(.55 + .72*energy) + .14*sin(1.31*t + 2.*x);
  float d = y - center;
  float spread = .23 + .69*pow(.5 + .5*sin(t*1.68 - .9), 1.7) + .11*energy;
  float lower = d + spread*(.47 + .56*z) + .08*cos(3.*x - t);
  float upper = d - spread*(.41 + .49*z) - .19*cos(3.*x + t);
  float blur = .055 + .19*(1. - z);
  float band = smoothstep(-blur, blur, lower) * (1. - smoothstep(-.24-blur, .15+blur, upper));
  vec3 shell = mix(vec3(.99,.97,1.), mix(base, vec3(1.), .74), .27 + .45*(1.-z) + .18*x - .09*y);
  shell += vec3(.05,.035,.0)*smoothstep(.1, 1., -x-y);
  vec3 core = mix(base, glow, smoothstep(-.28, .3, d + .21*sin(2.6*x + 1.9*t)));
  core = mix(core, base*.69, .54*exp(-12.*(d+.15)*(d+.15)));
  float sheen = exp(-pow(abs(lower-.09)*8., 2.));
  core += vec3(.015,.17,.16)*sheen*z;
  vec2 light = p - vec2(.43*sin(t), .17);
  core += .26*exp(-5.*dot(light, light));
  vec3 col = mix(shell, core, band*(.28 + .72*smoothstep(.04, .53, z)));
  col = mix(col, glow, .19*pow(1.-z, 1.6));
  col += .1*pow(1.-z, 3.) + .1*smoothstep(.38, .99, y);
  float ring = abs(r - fract(t*.48)*1.14);
  col = mix(col, vec3(1.), pulse*.46*exp(-ring*ring*1250.));
  gl_FragColor = vec4(col, 1. - smoothstep(.98, 1.01, r));
}
