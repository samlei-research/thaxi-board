import sys, time
sys.path.insert(0, 'dashboard')
from transport import FrameSubscriber

sub = FrameSubscriber('front_mid')
for i in range(5):
    f = sub.poll()
    if f:
        img = f.as_image()
        print(f'frame {i}: slot={f.meta.slot} seq={f.meta.seq} shape={img.shape} dtype={img.dtype} mean={img.mean():.1f}', flush=True)
    time.sleep(0.2)
sub.close()
