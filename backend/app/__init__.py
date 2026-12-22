"""게이트웨이. numpy 의 행렬 곱을 **한 스레드로** 돌린다.

여기서 하는 행렬 곱은 작다(길 모델 · IK). 코어 수만큼 스레드를 풀면 서로 기다리느라 오히려 늦고, 기계가 바쁘면 훨씬 늦다 —
길 하나가 8ms 에서 118ms 가 됐다(20코어, 부하 40에서 실측 2026-12-22). OpenBLAS 는 numpy 를 처음 읽을 때 이 값을 본다.
자식(학습 · 추론)에게는 물려주지 않는다 — 그쪽은 자기 형편대로 정한다.
"""

import os

if "OPENBLAS_NUM_THREADS" not in os.environ:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    import numpy  # noqa: F401

    del os.environ["OPENBLAS_NUM_THREADS"]
