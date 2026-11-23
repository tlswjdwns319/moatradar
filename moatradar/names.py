"""13F 종목명(영어) -> 한글 표기. 목록에 없으면 영어 원문을 그대로 쓴다(없는 이름을 지어내지 않는다)."""
import re

# 키는 영문 소문자 숫자만 남긴 앞부분. 긴 키부터 먼저 맞춘다.
KO = {
    "applei": "애플", "bankamer": "뱅크오브아메리카", "americanexpress": "아메리칸익스프레스",
    "cocacola": "코카콜라", "chevron": "셰브론", "occidentalpet": "옥시덴탈 페트롤리엄",
    "kraftheinz": "크래프트하인즈", "moodys": "무디스", "chubb": "처브", "davita": "다비타",
    "kroger": "크로거", "visa": "비자", "mastercard": "마스터카드", "amazoncom": "아마존",
    "allyfinl": "얼라이 파이낸셜", "citigroup": "씨티그룹", "lennar": "레나",
    "capitalonefinl": "캐피탈원 파이낸셜", "verisign": "베리사인", "nucor": "누코",
    "dominospizza": "도미노피자", "poolcorp": "풀 코퍼레이션", "nvr": "NVR", "hpinc": "HP",
    "celanese": "셀라니즈", "aonplc": "에이온", "marshmclennan": "마쉬앤맥레넌",
    "unitedhealth": "유나이티드헬스", "deltaair": "델타항공", "jefferiesfinl": "제프리스 파이낸셜",
    "lamaradvertising": "라마 어드버타이징", "sirius": "시리우스XM", "ultabeauty": "얼타뷰티",
    "louisianapacific": "루이지애나퍼시픽", "nuhldgs": "누홀딩스", "tmobile": "티모바일",
    "alphabet": "알파벳", "bendingspoons": "벤딩스푼즈", "libertysirius": "리버티 시리우스XM",
    "libertylive": "리버티 라이브", "atlantabraves": "애틀랜타 브레이브스", "stoneco": "스톤코",
    "heico": "헤이코", "nvidia": "엔비디아", "paramount": "파라마운트", "liberty": "리버티",
}
_ORDER = sorted(KO, key=len, reverse=True)


def ko_name(name):
    k = re.sub(r"[^a-z0-9]", "", name.lower())
    for p in _ORDER:
        if k.startswith(p):
            return KO[p]
    return name
