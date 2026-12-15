import hashlib
import os
from datetime import date
from time import mktime

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def aes_gcm_128_encrypt(key, plaintext, associated_data):
    iv = os.urandom(12)
    encryptor = Cipher(
        algorithms.AES(key),
        modes.GCM(iv, min_tag_length=16),
    ).encryptor()
    encryptor.authenticate_additional_data(associated_data)
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()
    return (iv, ciphertext, encryptor.tag)


def aes_gcm_128_decrypt(key, associated_data, iv, ciphertext, tag):
    decryptor = Cipher(
        algorithms.AES(key),
        modes.GCM(iv, tag, min_tag_length=16),
    ).decryptor()
    decryptor.authenticate_additional_data(associated_data)
    return decryptor.update(ciphertext) + decryptor.finalize()


def md5(code: str) -> str:
    # md5加密算法
    md5s = hashlib.md5()
    md5s.update(code.encode())
    codes = md5s.hexdigest()

    return codes


def get_file_md5(file_path: str) -> str:
    '''计算文件MD5，假设是文件'''
    myhash = hashlib.md5()
    with open(file_path, 'rb') as f:
        while True:
            b = f.read(8192)
            if not b:
                break
            myhash.update(b)

    return myhash.hexdigest()


def try_rename(path: str, new_path: str) -> str:
    '''尝试重命名文件，并尝试避免命名冲突（在后面加自增数字），返回最终路径'''
    final_path = new_path
    if os.path.exists(new_path):
        i = 1
        while os.path.exists(new_path + str(i)):
            i += 1

        final_path = new_path + str(i)

    os.rename(path, final_path)
    return final_path


def get_today_timestamp():
    '''相对于本机本地时间的今天0点的时间戳'''
    return int(mktime(date.today().timetuple()))


def parse_version(s: str) -> 'list[int]':
    '''解析版本号'''
    s_number = "".join(x for x in s if x.isdigit() or x == '.')
    return list(map(int, [x for x in s_number.split('.') if x != '']))


# Play-timestamp normalization: the single source of truth for every write path.
# `best_score` / `recent30` / `arcaea_log.db` store Unix **seconds** (10 digits);
# `user.time_played` and `user_save.createdAt` store **milliseconds** (13 digits).
# Client uploads may arrive in either unit, and historical rows may have been
# divided by 1000 twice, so never inline these thresholds again.
MS_TO_SEC_THRESHOLD = 100_000_000_000   # 1e11: anything larger is milliseconds
OVER_DIVIDED_LOW = 1_000_000            # 1e6
OVER_DIVIDED_HIGH = 100_000_000         # 1e8


def normalize_time_played(raw) -> int:
    '''Coerce a play timestamp to Unix seconds.

    * `> 1e11` is treated as milliseconds and divided by 1000.
    * `1e6 <= tp < 1e8` was over-divided once by a buggy path, so it is multiplied
      back to avoid `1970-01-22` style values.
    * Anything else (including 0 and unparseable input) becomes int seconds.
    '''
    try:
        tp = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    if tp > MS_TO_SEC_THRESHOLD:
        return tp // 1000
    if OVER_DIVIDED_LOW <= tp < OVER_DIVIDED_HIGH:
        return tp * 1000
    return tp
