import os
import sys
import requests
import json
import time
import urllib.parse
from mcp.server.fastmcp import FastMCP

# Create MCP server for HIRA Health Services
mcp = FastMCP("hira-health-mcp")

# 인증키는 환경변수 HIRA_API_KEY로만 받는다(저장소·코드에 쓰지 않음)
DEFAULT_HIRA_API_KEY = ""
HIRA_DISEASE_ENDPOINT = "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList1"
HIRA_DETAIL_ENDPOINT = "https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getDtlInfo2.8"
HIRA_ADSC_DAMT_ENDPOINT = "https://apis.data.go.kr/B551182/adscDamtDmdAdmInqService1.1"
HIRA_MDFEE_ENDPOINT = "https://apis.data.go.kr/B551182/mdfeeCrtrInfoService"
HIRA_NON_PAYMENT_ENDPOINT = "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService"


def _env_seconds(name, default):
    try:
        value = float(os.environ.get(name, ""))
        return value if value > 0 else default
    except ValueError:
        return default


# (연결, 응답) 대기 시간(초). HIRA 응답이 5~19초 걸리는 일이 있어 응답 대기를 45초로 둔다(2026-12-23 실측).
# 환경변수 HIRA_CONNECT_TIMEOUT·HIRA_READ_TIMEOUT으로 바꿀 수 있다.
HIRA_TIMEOUT = (_env_seconds("HIRA_CONNECT_TIMEOUT", 10.0), _env_seconds("HIRA_READ_TIMEOUT", 45.0))


def _as_dict(value):
    """HIRA는 결과가 없거나 오류일 때 body·items를 빈 문자열로 준다. dict가 아니면 빈 dict로 본다."""
    return value if isinstance(value, dict) else {}


def _hira_header(data):
    """응답 header의 (resultCode, resultMsg). 코드는 '00'처럼 두 자리 문자열로 맞춘다."""
    header = _as_dict(_as_dict(_as_dict(data).get("response")).get("header"))
    code = str(header.get("resultCode", "")).strip()
    if code.isdigit():
        code = code.zfill(2)
    return code, str(header.get("resultMsg", "")).strip()


def _item_list(body):
    """body.items.item을 항상 list[dict]로 돌려준다(1건이면 dict, 0건이면 빈 문자열로 오는 경우 처리)."""
    item = _as_dict(_as_dict(body).get("items")).get("item", [])
    if isinstance(item, dict):
        item = [item]
    return [i for i in item if isinstance(i, dict)] if isinstance(item, list) else []

def _interactive():
    """키 입력을 받을 수 있는 실제 콘솔(터미널)에서 실행 중인지. 파이프·NUL·MCP 표준입출력이면 False."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
        if os.name == "nt":  # Windows는 NUL 장치도 isatty()가 참이므로 콘솔 모드를 직접 확인한다
            import ctypes
            import msvcrt
            mode = ctypes.c_uint()
            return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()), ctypes.byref(mode)))
        return True
    except Exception:
        return False


def _get_api_key():
    """HIRA 인증키(환경변수 HIRA_API_KEY). 없으면 오류를 안내하고 키 입력을 요청한다.
    직접 실행(대화형 터미널)에서는 키를 입력받고, MCP 서버로 실행 중이면(표준입출력이 통신 채널)
    입력을 받을 수 없으므로 키 입력을 요청하라는 오류를 돌려준다. 키는 저장소·코드에 쓰지 않는다."""
    key = os.environ.get("HIRA_API_KEY", DEFAULT_HIRA_API_KEY).strip()
    if key:
        return key
    if _interactive():
        import getpass
        print("[오류] HIRA 인증키가 없습니다: 환경변수 HIRA_API_KEY가 설정되지 않았습니다.", file=sys.stderr)
        key = getpass.getpass("공공데이터포털 HIRA 인증키를 입력하세요 (입력 내용은 화면에 표시되지 않음): ").strip()
        if key:
            os.environ["HIRA_API_KEY"] = key
            return key
    raise RuntimeError(
        "[오류] HIRA 인증키가 없습니다(환경변수 HIRA_API_KEY 미설정). "
        "사용자에게 공공데이터포털(data.go.kr) 건강보험심사평가원 API 인증키 입력을 요청한 뒤, "
        "MCP 서버 설정의 env에 HIRA_API_KEY로 넣고 서버를 다시 연결하세요."
    )


@mcp.tool()
def search_hira_disease_info(
    sickNm: str = "",
    sickCd: str = "",
    sickType: int = 1,
    medTp: int = 1,
    pageNo: int = 1,
    numOfRows: int = 50
) -> str:
    """
    건강보험심사평가원(HIRA) 질병정보서비스(diseaseInfoService1)를 통해 상병코드 및 질병명 목록을 조회합니다.
    
    :param sickNm: 상병명 검색어 (예: '요통', '관절염', '감기', '한방')
    :param sickCd: 상병코드 필터 (예: 'M54', 'K11', 'A00')
    :param sickType: 상병 구분 (1: 3단 상병코드, 2: 4단 상병코드)
    :param medTp: 진료과목/의과 구분 (1: 의과, 2: 치과 등)
    :param pageNo: 페이지 번호 (기본 1)
    :param numOfRows: 조회 건수 (기본 50, 최대 500)
    :return: 상병코드(sickCd), 질병명(sickNm), 영문 질병명(sickEngNm) 목록 JSON
    """
    api_key = _get_api_key()
    sickCd = sickCd.strip()
    sickNm = sickNm.strip()

    # API 자체 검색(diseaseType + searchText)을 쓴다. 검색어 없이 전체 목록을 부르면
    # HIRA 서버가 resultCode 99와 빈 문자열 body를 돌려준다(2026-12-23 실측).
    params = {"sickType": sickType, "medTp": medTp, "pageNo": pageNo, "numOfRows": numOfRows, "_type": "json"}
    if sickCd:
        params.update(diseaseType="SICK_CD", searchText=sickCd)
    elif sickNm:
        params.update(diseaseType="SICK_NM", searchText=sickNm)

    # resultCode 99(HIRA 서버 DB 연결 풀 부족)는 일시 장애라 잠시 뒤 최대 2번 다시 묻는다(2026-12-23 실측).
    for attempt in range(3):
        try:
            # 인증키는 발급받은 형태 그대로 URL에 붙인다(Encoding 키를 params로 넘기면 이중 인코딩된다).
            res = requests.get(f"{HIRA_DISEASE_ENDPOINT}?serviceKey={api_key}", params=params, timeout=HIRA_TIMEOUT)
            res.raise_for_status()
            data = res.json()
        except Exception as e:
            return json.dumps({"success": False, "error": f"API 호출 오류: {str(e)}"}, ensure_ascii=False, indent=2)
        code, msg = _hira_header(data)
        if code != "99" or attempt == 2:
            break
        time.sleep(2 * (attempt + 1))

    if code != "00":
        return json.dumps({
            "success": False,
            "error": f"HIRA 오류 resultCode={code}: {msg}",
            "hint": "" if (sickCd or sickNm) else "sickCd 또는 sickNm 검색어를 넣어 다시 조회하세요.",
        }, ensure_ascii=False, indent=2)

    body = _as_dict(data.get("response", {}).get("body"))
    items = []
    for item in _item_list(body):
        cd = str(item.get("sickCd", ""))
        nm = str(item.get("sickNm", ""))
        eng = str(item.get("sickEngNm", ""))
        # 코드와 이름을 함께 준 경우 이름은 받은 결과 안에서 거른다.
        if sickCd and sickNm and not (sickNm in nm or sickNm.lower() in eng.lower()):
            continue
        items.append({"sickCd": cd, "sickNm": nm, "sickEngNm": eng})

    return json.dumps({
        "success": True,
        "pageNo": pageNo,
        "numOfRows": numOfRows,
        "totalCount": len(items) if (sickCd and sickNm) else body.get("totalCount", len(items)),
        "items": items
    }, ensure_ascii=False, indent=2)

@mcp.tool()
def get_hira_hospital_detail_info(
    ykiho: str = "",
    pageNo: int = 1,
    numOfRows: int = 10
) -> str:
    """
    건강보험심사평가원(HIRA) 의료기관별상세정보서비스(MadmDtlInfoService2.8)를 통해 
    특정 의료기관(요양기호 기준) 또는 의료기관 세부 현황 정보(주소, 전화번호, 시설, 인력 등)를 조회합니다.

    :param ykiho: 암호화된 요양기호 (특정 병의원 지정 시 입력)
    :param pageNo: 페이지 번호 (기본 1)
    :param numOfRows: 조회 건수 (기본 10)
    :return: 의료기관 상세 정보 JSON
    """
    api_key = _get_api_key()
    endpoint = os.environ.get("HIRA_DETAIL_ENDPOINT", HIRA_DETAIL_ENDPOINT)
    
    if not endpoint.endswith("getDtlInfo2.8"):
        endpoint = f"{endpoint.rstrip('/')}/getDtlInfo2.8"
        
    url = f"{endpoint}?serviceKey={api_key}&pageNo={pageNo}&numOfRows={numOfRows}&_type=json"
    if ykiho:
        url += f"&ykiho={ykiho}"
        
    try:
        res = requests.get(url, timeout=HIRA_TIMEOUT)
        res.raise_for_status()
        data = res.json()
        
        body = data.get("response", {}).get("body", {})
        total_count = body.get("totalCount", 0)
        items = body.get("items", {})
        
        item_list = []
        if items:
            item_list = items.get("item", [])
            if isinstance(item_list, dict):
                item_list = [item_list]

        return json.dumps({
            "success": True,
            "pageNo": pageNo,
            "numOfRows": numOfRows,
            "totalCount": total_count,
            "items": item_list
        }, ensure_ascii=False, indent=2)
        
    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"API 호출 오류: {str(e)}"
        }, ensure_ascii=False, indent=2)

@mcp.tool()
def get_hira_adsc_damt_info(
    operationName: str = "",
    ykiho: str = "",
    clCd: str = "",
    pageNo: int = 1,
    numOfRows: int = 10,
    extraParamsJson: str = "{}"
) -> str:
    """
    건강보험심사평가원(HIRA) 가산금액 청구관리 정보 조회 서비스(adscDamtDmdAdmInqService1.1)를 조회합니다.

    :param operationName: 세부 오퍼레이션 명칭 (생략 시 기본 엔드포인트 URL 호출)
    :param ykiho: 암호화된 요양기호
    :param clCd: 종별코드 (예: 21 병원, 31 의원, 92 한의원 등)
    :param pageNo: 페이지 번호 (기본 1)
    :param numOfRows: 조회 건수 (기본 10)
    :param extraParamsJson: 추가 요청 파라미터 JSON 문자열 (예: '{"stdrYm": "202401"}')
    :return: 조회 결과 JSON
    """
    api_key = _get_api_key()
    base_endpoint = os.environ.get("HIRA_ADSC_DAMT_ENDPOINT", HIRA_ADSC_DAMT_ENDPOINT).rstrip('/')
    
    endpoint = f"{base_endpoint}/{operationName}" if operationName else base_endpoint
    
    params = {
        "serviceKey": urllib.parse.unquote(api_key),
        "pageNo": pageNo,
        "numOfRows": numOfRows,
        "_type": "json"
    }
    if ykiho:
        params["ykiho"] = ykiho
    if clCd:
        params["clCd"] = clCd
        
    if extraParamsJson:
        try:
            extra = json.loads(extraParamsJson)
            if isinstance(extra, dict):
                params.update(extra)
        except Exception:
            pass
            
    try:
        res = requests.get(endpoint, params=params, timeout=HIRA_TIMEOUT)
        res.raise_for_status()
        
        try:
            data = res.json()
            return json.dumps(data, ensure_ascii=False, indent=2)
        except Exception:
            return json.dumps({
                "success": True,
                "status_code": res.status_code,
                "raw_text": res.text
            }, ensure_ascii=False, indent=2)
            
    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"API 호출 오류: {str(e)}"
        }, ensure_ascii=False, indent=2)

@mcp.tool()
def get_hira_mdfee_crtr_info(
    operationName: str = "",
    feeCd: str = "",
    feeNm: str = "",
    pageNo: int = 1,
    numOfRows: int = 10,
    extraParamsJson: str = "{}"
) -> str:
    """
    건강보험심사평가원(HIRA) 수가기준정보서비스(mdfeeCrtrInfoService)를 조회합니다.
    행위수가코드, 한방수가, 약국/진료 수가 기준정보 및 심사 기준을 확인할 수 있습니다.

    :param operationName: 세부 오퍼레이션 명칭 (생략 시 기본 엔드포인트 URL 호출)
    :param feeCd: 의료수가코드 (예: 침술, 첩약, 진찰료 수가코드 등)
    :param feeNm: 의료수가코드명 검색어 (예: '침술', '구술', '부항')
    :param pageNo: 페이지 번호 (기본 1)
    :param numOfRows: 조회 건수 (기본 10)
    :param extraParamsJson: 추가 요청 파라미터 JSON 문자열
    :return: 수가기준정보 조회 결과 JSON
    """
    api_key = _get_api_key()
    base_endpoint = os.environ.get("HIRA_MDFEE_ENDPOINT", HIRA_MDFEE_ENDPOINT).rstrip('/')
    
    endpoint = f"{base_endpoint}/{operationName}" if operationName else base_endpoint
    
    params = {
        "serviceKey": urllib.parse.unquote(api_key),
        "pageNo": pageNo,
        "numOfRows": numOfRows,
        "_type": "json"
    }
    if feeCd:
        params["mdfeeCd"] = feeCd
    if feeNm:
        params["mdfeeNm"] = feeNm
        
    if extraParamsJson:
        try:
            extra = json.loads(extraParamsJson)
            if isinstance(extra, dict):
                params.update(extra)
        except Exception:
            pass
            
    try:
        res = requests.get(endpoint, params=params, timeout=HIRA_TIMEOUT)
        res.raise_for_status()
        
        try:
            data = res.json()
            return json.dumps(data, ensure_ascii=False, indent=2)
        except Exception:
            return json.dumps({
                "success": True,
                "status_code": res.status_code,
                "raw_text": res.text
            }, ensure_ascii=False, indent=2)
            
    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"API 호출 오류: {str(e)}"
        }, ensure_ascii=False, indent=2)

@mcp.tool()
def get_hira_non_payment_damt_info(
    operationName: str = "getNonPaymentItemCodeList",
    itemCd: str = "",
    ykiho: str = "",
    clCd: str = "",
    sidoCd: str = "",
    sgguCd: str = "",
    pageNo: int = 1,
    numOfRows: int = 10,
    extraParamsJson: str = "{}"
) -> str:
    """
    건강보험심사평가원(HIRA) 비급여진료비정보서비스(nonPaymentDamtInfoService)를 조회합니다.
    비급여 항목 코드 목록, 의료기관별 비급여 진료비용 및 항목 상세 정보를 확인할 수 있습니다.

    :param operationName: 오퍼레이션 명칭 (기본값: 'getNonPaymentItemCodeList', 병원목록: 'getNonPaymentItemHospList', 상세: 'getNonPaymentItemHospDtlList')
    :param itemCd: 비급여 항목코드/분류코드
    :param ykiho: 암호화된 요양기호 (특정 병의원 지정 시)
    :param clCd: 종별코드 (예: 01 상급종합, 11 종합병원, 21 병원, 31 의원, 92 한의원 등)
    :param sidoCd: 시도코드 (예: 11 서울, 35 전북, 31 경기 등)
    :param sgguCd: 시군구코드
    :param pageNo: 페이지 번호 (기본 1)
    :param numOfRows: 조회 건수 (기본 10)
    :param extraParamsJson: 추가 요청 파라미터 JSON 문자열
    :return: 비급여 진료비 정보 JSON
    """
    api_key = _get_api_key()
    base_endpoint = os.environ.get("HIRA_NON_PAYMENT_ENDPOINT", HIRA_NON_PAYMENT_ENDPOINT).rstrip('/')
    
    endpoint = f"{base_endpoint}/{operationName}" if operationName else base_endpoint
    
    params = {
        "serviceKey": urllib.parse.unquote(api_key),
        "pageNo": pageNo,
        "numOfRows": numOfRows,
        "_type": "json"
    }
    if itemCd:
        params["itemCd"] = itemCd
    if ykiho:
        params["ykiho"] = ykiho
    if clCd:
        params["clCd"] = clCd
    if sidoCd:
        params["sidoCd"] = sidoCd
    if sgguCd:
        params["sgguCd"] = sgguCd
        
    if extraParamsJson:
        try:
            extra = json.loads(extraParamsJson)
            if isinstance(extra, dict):
                params.update(extra)
        except Exception:
            pass
            
    try:
        res = requests.get(endpoint, params=params, timeout=HIRA_TIMEOUT)
        res.raise_for_status()

        try:
            data = res.json()
        except Exception:
            return json.dumps({
                "success": True,
                "status_code": res.status_code,
                "raw_text": res.text
            }, ensure_ascii=False, indent=2)
        # 다른 도구와 같은 형식: success·resultCode를 앞에 두고 HIRA 원응답은 data에 담는다(2026-12-23).
        code, msg = _hira_header(data)
        return json.dumps({
            "success": code == "00",
            "resultCode": code,
            "resultMsg": msg,
            "data": data
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"API 호출 오류: {str(e)}"
        }, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    mcp.run()
