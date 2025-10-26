import socket, argparse, json, os, hashlib, sys, time

CHUNK = 65536

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def recv_exact(sock, n):
    data = b''
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            raise ConnectionError('Soket beklenmedik şekilde kapandı')
        data += part
    return data

def send_header(sock, meta):
    j = json.dumps(meta).encode()
    sock.sendall(len(j).to_bytes(4, 'big'))
    sock.sendall(j)

def recv_header(sock):
    n = int.from_bytes(recv_exact(sock, 4), 'big')
    return json.loads(recv_exact(sock, n).decode())

def sanitize_path(p: str):
    # Çevresel tırnakları ve boşlukları temizle, normalize et
    p = (p or '').strip().strip('"')
    if p == '':
        return ''
    return os.path.normpath(p)


def connect_with_retry(host: str, port: int, attempts: int = 30, delay_sec: float = 1.0):
    last_err = None
    for i in range(1, attempts + 1):
        try:
            s = socket.create_connection((host, port), timeout=5)
            return s
        except (ConnectionRefusedError, TimeoutError, OSError) as e:
            last_err = e
            print(f"Bağlantı denemesi {i}/{attempts} başarısız: {e}")
            time.sleep(delay_sec)
    raise ConnectionError(f"{host}:{port} hedefine bağlanılamadı: {last_err}")

def source(file_path, next_host, next_port):
    size = os.path.getsize(file_path)
    meta = {
        'filename': os.path.basename(file_path),
        'filesize': size,
        'sha256': sha256_file(file_path)
    }
    # s.connect yerine otomatik yeniden deneme
    s = connect_with_retry(next_host, next_port)
    send_header(s, meta)
    with open(file_path, 'rb') as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            s.sendall(b)
    s.close()
    print('Gönderildi:', meta['filename'], '->', next_host, next_port)

def relay(listen_host, listen_port, next_host, next_port, save_dir=None):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((listen_host, listen_port))
    srv.listen(1)
    print('Dinleniyor:', listen_host, listen_port)
    c, addr = srv.accept()
    print('Bağlandı:', addr)
    meta = recv_header(c)
    # out.connect yerine otomatik yeniden deneme
    out = connect_with_retry(next_host, next_port)
    send_header(out, meta)
    wf = None
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)
        wf = open(os.path.join(save_dir, meta['filename']), 'wb')
    remaining = meta['filesize']
    while remaining > 0:
        b = c.recv(min(CHUNK, remaining))
        if not b:
            break
        out.sendall(b)
        if wf:
            wf.write(b)
        remaining -= len(b)
    if wf:
        wf.close()
    c.close(); out.close(); srv.close()
    print('Aktarıldı:', meta['filename'], '->', next_host, next_port)

def finalize_out_path(meta_filename: str, out_path: str | None):
    # Kullanıcı bir klasör vermişse içine meta_filename ile kaydedelim
    p = sanitize_path(out_path or '')
    if p == '' or p == '.' or p == './' or p == '.\\':
        return meta_filename
    if p.endswith(os.sep) or os.path.isdir(p):
        try:
            os.makedirs(p, exist_ok=True)
        except Exception:
            # klasör oluşturulamazsa çalışma dizininde meta_filename'e düş
            return meta_filename
        return os.path.join(p, meta_filename)
    # Tam dosya yolu verilmişse
    d = os.path.dirname(p) or '.'
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return meta_filename
    return p

def sink(listen_host, listen_port, out_path=None):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((listen_host, listen_port))
    srv.listen(1)
    print('Dinleniyor:', listen_host, listen_port)
    c, addr = srv.accept()
    print('Bağlandı:', addr)
    meta = recv_header(c)
    # Çıktı yolu sonlandırma: dizin verilmişse dosya adını ekle
    final_out = finalize_out_path(meta['filename'], out_path)
    h = hashlib.sha256()
    remaining = meta['filesize']
    try:
        with open(final_out, 'wb') as f:
            while remaining > 0:
                b = c.recv(min(CHUNK, remaining))
                if not b:
                    break
                f.write(b)
                h.update(b)
                remaining -= len(b)
    except Exception as e:
        print('HATA: Dosya yazılırken hata oluştu:', e)
    finally:
        try:
            c.close(); srv.close()
        except Exception:
            pass
    ok = h.hexdigest() == meta['sha256']
    print('Tamamlandı. Dosya:', final_out, 'Doğrulama:', ('OK' if ok else 'HATALI'))

def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        # Yedek yöntem: hostname üzerinden çözümle
        ip = socket.gethostbyname(socket.gethostname())
    finally:
        try:
            s.close()
        except Exception:
            pass
    return ip


def ask_input(prompt, default=None, validator=None):
    while True:
        if default is not None:
            val = input(f"{prompt} [{default}]: ").strip()
            if val == "":
                val = default
        else:
            val = input(f"{prompt}: ").strip()
        if validator:
            ok, msg = validator(val)
            if not ok:
                print("Hatalı giriş:", msg)
                continue
        return val


def validate_port(p):
    try:
        n = int(p)
        if 1 <= n <= 65535:
            return True, ""
        else:
            return False, "Port 1-65535 aralığında olmalı."
    except ValueError:
        return False, "Port bir sayı olmalı."


def validate_ip(ip):
    parts = ip.split('.')
    if len(parts) != 4:
        return False, "IPv4 biçimi değil."
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return False, "IP rakamlar içermeli."
    for n in nums:
        if not (0 <= n <= 255):
            return False, "IP 0-255 aralığında olmalı."
    return True, ""


def interactive_wizard():
    print("TCP Dosya Zinciri Sihirbazı")
    print("Roller: 1) Kaynak (source)  2) Aktarıcı (relay)  3) Alıcı (sink)")
    local_ip = get_local_ip()
    print(f"Bu bilgisayarın yerel IP adresi: {local_ip}")
    print("Not: Bu IP adresini, senden dosya gönderecek kişi 'next-host' olarak kullanmalı.")
    while True:
        role = ask_input("Rol seçiniz [1/2/3]", validator=lambda x: (x in {'1','2','3'}, "1, 2 veya 3 giriniz"))
        if role == '1':
            file_path = ask_input("Gönderilecek dosyanın tam yolu", validator=lambda p: (os.path.isfile(p), "Dosya bulunamadı"))
            next_host = ask_input("Bir sonraki kişinin IP adresi", validator=validate_ip)
            next_port = int(ask_input("Bir sonraki kişinin portu", default="5000", validator=validate_port))
            source(file_path, next_host, next_port)
            break
        elif role == '2':
            listen_port = int(ask_input("Bu bilgisayarda dinlenecek port", default="5000", validator=validate_port))
            next_host = ask_input("Bir sonraki kişinin IP adresi", validator=validate_ip)
            next_port = int(ask_input("Bir sonraki kişinin portu", default="5000", validator=validate_port))
            save_choice = ask_input("Ara kopya kaydedilsin mi? (E/H)", default="E", validator=lambda x: (x.upper() in {'E','H'}, "E veya H giriniz"))
            save_dir = None
            if save_choice.upper() == 'E':
                save_dir = ask_input("Kayıt klasörü", default=os.path.join('.', 'received'))
            print(f"Bu bilgisayarı dinletmek için IP: {local_ip}, port: {listen_port}")
            relay('0.0.0.0', listen_port, next_host, next_port, save_dir)
            break
        else:  # role == '3'
            listen_port = int(ask_input("Bu bilgisayarda dinlenecek port", default="5000", validator=validate_port))
            out_path = ask_input("Kaydedilecek dosya yolu (boş bırakılırsa otomatik ad)", default="")
            if out_path.strip() == "":
                out_path = None
            print(f"Bu bilgisayarı dinletmek için IP: {local_ip}, port: {listen_port}")
            sink('0.0.0.0', listen_port, out_path)
            break

def main():
    # Eğer parametre verilmemişse interaktif sihirbazı başlat
    if len(sys.argv) == 1:
        try:
            interactive_wizard()
        except KeyboardInterrupt:
            print("\nİşlem iptal edildi.")
        return
    ap = argparse.ArgumentParser(description='TCP dosya zinciri (source/relay/sink)')
    sub = ap.add_subparsers(dest='role', required=True)
    aps = sub.add_parser('source')
    aps.add_argument('--file', required=True)
    aps.add_argument('--next-host', required=True)
    aps.add_argument('--next-port', type=int, required=True)
    apr = sub.add_parser('relay')
    apr.add_argument('--listen-host', default='0.0.0.0')
    apr.add_argument('--listen-port', type=int, required=True)
    apr.add_argument('--next-host', required=True)
    apr.add_argument('--next-port', type=int, required=True)
    apr.add_argument('--save-dir')
    apk = sub.add_parser('sink')
    apk.add_argument('--listen-host', default='0.0.0.0')
    apk.add_argument('--listen-port', type=int, required=True)
    apk.add_argument('--out-path')
    args = ap.parse_args()
    if args.role == 'source':
        source(args.file, args.next_host, args.next_port)
    elif args.role == 'relay':
        relay(args.listen_host, args.listen_port, args.next_host, args.next_port, args.save_dir)
    elif args.role == 'sink':
        sink(args.listen_host, args.listen_port, args.out_path)

if __name__ == '__main__':
    main()