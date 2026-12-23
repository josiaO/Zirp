"""The fold-out help of every setting under Integrations and Advanced.

What it does, and when to change it, for someone who did not build Zirp. A test
fails when a setting has no help here.
"""

HELP: dict[str, str] = {
    # ------------------------------------------------------------- e-mail --
    "alerts_email_provider": "Which service carries Zirp's e-mail. Resend is the easy one: open a free account at resend.com, prove that you "
        "own your domain there, then paste one key here. Choose the mail server to send through an account you already have, such as Gmail or "
        "your company's mail. Only the fields of the choice you make are shown and used.",
    "alerts_resend_api_key": "The key that lets Zirp send from your Resend account. At resend.com open API Keys, create one with \"Sending "
        "access\", copy it and paste it here. It is kept on this server and never shown again. If it leaks, delete it at Resend and paste a new one.",
    "alerts_smtp_from": "The address people see as the sender. With Resend its domain must be verified at resend.com/domains; until then "
        "onboarding@resend.dev works, but only for mail to your own Resend address. With a mail server use the address of that account.",
    "alerts_email_from_name": "The name people see next to the address, for example the name of your car park. Empty: only the address is shown.",
    "alerts_smtp_host": "The outgoing (SMTP) server of your mail provider. Gmail: smtp.gmail.com. Microsoft 365: smtp.office365.com. Your "
        "provider's help page names it.",
    "alerts_smtp_port": "The door on the mail server. 587 is right for most providers, with STARTTLS. 465 is encrypted from the start: choose SSL.",
    "alerts_smtp_security": "How the connection is encrypted before the password is sent. STARTTLS goes with port 587, SSL with port 465. \"None\" is only for an old mail server on your own network that cannot encrypt.",
    "alerts_smtp_starttls": "Encrypts the connection before the password is sent. Leave it on. Switch it off only for an old mail server on "
        "your own network that can't encrypt.",
    "alerts_smtp_verify_certificate": "Makes sure Zirp is talking to the real mail server before it sends the password. Leave it on. Switch it "
        "off only for your own mail server with a home-made certificate.",
    "alerts_smtp_username": "Usually the whole e-mail address of the account. Leave it empty if your mail server needs no sign-in.",
    "alerts_smtp_password": "The password of that mail account. Gmail and Outlook do not accept your normal password here: create an \"app "
        "password\" in the account's security page and paste that.",
    # ---------------------------------------------------------------- SMS --
    "alerts_sms_provider": "Who sends the text messages. Africa's Talking is ready to use with an account. Custom sends to any other company's "
        "web address, using the message you write below.",
    "alerts_africastalking_username": "The user name of your Africa's Talking app, shown on their dashboard. \"sandbox\" is their test account and sends no real SMS.",
    "alerts_africastalking_api_key": "Create it on the Africa's Talking dashboard under Settings, API Key. It is kept on this server and never shown again.",
    "alerts_africastalking_sender_id": "The name people see instead of a phone number, for example your car park's name. The SMS company must "
        "approve it first; until then leave it empty, or messages are refused.",
    "alerts_africastalking_base_url": "The web address Zirp sends to. Change it only to use their test (sandbox) address.",
    "alerts_sms_custom_url": "The address your SMS company gives for sending a message. It must start with https:// when you also send a key.",
    "alerts_sms_custom_token": "The key your SMS company asks for, written exactly as they show it for the Authorization header, often "
        "starting with \"Bearer\". It is kept on this server and never shown again.",
    "alerts_sms_custom_body": "What Zirp sends, in the form your SMS company describes. Zirp puts the phone number, the text and the sender "
        "name in place of {to}, {message} and {sender}.",
    # ------------------------------------------------- webhook, delivery --
    "alerts_webhook_secret": "A long random text that you also put in the system receiving the alerts. Zirp signs every message with it, so "
        "your system can refuse fakes. Empty: messages are not signed.",
    "alerts_lan_addresses": "Zirp sends alerts and custom SMS only to the internet. If the receiving system is a device on your own network, write its "
        "name or number here, separated by commas. Zirp never sends to its own computer.",
    "alerts_http_timeout_seconds": "How long Zirp waits for the SMS, e-mail or webhook service to answer once. Raise it on a slow internet "
        "connection. E-mail gets twice this time.",
    "alerts_max_attempts": "A message that fails is tried again after 15 seconds, then 30, and so on up to every hour. After this many tries "
        "Zirp gives up and marks it failed.",
    "alerts_poll_seconds": "How often Zirp looks for messages waiting to be sent. A smaller number sends sooner; 5 is fine.",
    "alerts_photo_link_hours": "Alerts carry a link to the photo of the car. After this many hours the link stops working, so an old message can't show it.",
    # ----------------------------------------------------------------- AI --
    "ai_enabled": "When Zirp is unsure about a plate, it asks Google's AI to read the same picture. The answer appears next to the plate on the "
        "Detections page and in Live Gates, to help a person decide. It never changes a plate, a fee or a barrier. It needs a key, internet, and the "
        "permission below.",
    "gemini_api_key": "Create it at aistudio.google.com/apikey with a Google account and paste it here. Then press Test the AI. It is kept on "
        "this server and never shown again.",
    "ai_model": "Which Google model answers. The one filled in is quick and cheap. Change it only when the test says Google no longer offers it; "
        "the current names are at ai.google.dev/gemini-api/docs/models.",
    "gemini_base_url": "Google's web address for the AI. Change it only if your company sends this traffic through its own gateway.",
    "ai_data_treatment_accepted": "Pictures of real number plates are personal data. While this is off, no real car is ever sent, so the AI only "
        "works for the test. Switch it on when your site agrees to that; a paid Google plan keeps the pictures out of Google's training.",
    "ai_send_vehicle_image": "Off: only the cut-out plate is sent. On: a small picture of the whole car goes too, and the AI also names its "
        "type and colour. It uses more of your Google allowance.",
    "ai_vehicle_image_max_px": "The whole-car picture is made this small before it is sent. Smaller is quicker and cheaper; 640 is enough for type and colour.",
    "ai_low_confidence_below": "Zirp gives every read a confidence from 0 to 1. Below this number it asks the AI. Higher asks more often; 0 asks "
        "only when the camera and Zirp disagree.",
    "ai_daily_request_cap": "A brake on cost. After this many questions Zirp stops asking until the next day (midnight UTC). 0 stops all questions.",
    "ai_min_interval_seconds": "Keeps one busy lane from using up the day's questions. A car read sooner than this after the last question on "
        "the same camera is not asked about.",
    "ai_timeout_seconds": "How long Zirp waits for an answer before going on without it. The lane never waits. Raise it if the test says there was no answer in time.",
    "ai_max_concurrency": "How many questions may be open at once. 2 is enough for a few lanes.",
    # ------------------------------------------------------------ printer --
    "printer_escpos_host": "The network address of a receipt printer with its own network cable or Wi-Fi, for example 192.0.2.50. Print the "
        "printer's own self-test page to find it. Then choose \"Network printer\" under Parking rules.",
    "printer_escpos_port": "9100 for almost every receipt printer.",
    "printer_width_dots": "How wide the QR code may be printed. Too wide and it is cut off; too narrow and phones can't scan it. 384 for 58 mm "
        "paper, 576 for 80 mm.",
    "printer_qr_mode": "Try another choice when the QR code prints as strange letters or not at all. A picture works on every printer but prints slower.",
    # ----------------------------------------------------------- payments --
    "payments_reconcile_seconds": "Zirp asks ClickPesa what happened to every payment that has not finished. A smaller number confirms sooner when their "
        "message to Zirp does not arrive.",
    "payments_intent_expiry_minutes": "A driver who starts a phone payment and does not type the PIN has this long. After that the request is "
        "closed and the driver can start again.",
    "payments_http_timeout_seconds": "How long Zirp waits for one answer from ClickPesa. Raise it on slow internet.",
    "mobile_money_webhook_secret": "Protects the address that practice payments report to. Real ClickPesa payments use their own checksum key, under Mobile money.",
    # ------------------------------------------------------------- public --
    "public_ingress_hosts": "If a tunnel gives your payment page an internet name, write that name here. Requests through it reach only the "
        "payment pages, never the staff screens. Empty: no internet name is used.",
    "admin_networks": "The sign-in page and the staff screens answer only computers on these networks. Empty means private addresses, which is "
        "right for most sites. Fill it in to allow only the office network, or to add a VPN. This server itself always gets in.",
    "kiosk_tls_port": "Android kiosks talk to this server over an encrypted connection on this port. After a change, "
        "open the new port under Users → Kiosk devices → Allow another network, and scan the setup code on every kiosk again. 0 switches encryption "
        "off: kiosks connected with it stop working, and money traffic is no longer protected.",
    "kiosk_tls_host": "Which of this server's network addresses accepts kiosks. 0.0.0.0 means all of them and is right for most sites.",
    "kiosk_tls_cert": "Leave empty: Zirp makes its own certificate and kiosks learn it when they are paired. Fill it in only to use your own; "
        "paired kiosks must then be paired again.",
    "kiosk_tls_key": "The private key file that belongs to your own certificate. Needed only when the field above is filled in.",
    # ------------------------------------------------------------- plates --
    "alpr_mode": "Who decides what the plate says. Together is the most reliable: Zirp and the camera check each other. A camera can have its own "
        "choice in its settings, which is then used instead.",
    "alpr_detector_confidence": "How sure Zirp must be that something is a number plate before it reads it. Lower finds more plates in bad light "
        "but also signs and stickers.",
    "alpr_min_ocr_confidence": "Reads less sure than this are thrown away. Lower it if good plates are missed; raise it if wrong plates appear.",
    "alpr_min_ocr_confidence_shaped": "The same limit for text that has the form of a real plate, such as T 123 ABC. It can be lower, because the form is already a good sign.",
    "recognition_high_confidence": "From this confidence a single read is trusted without a second one.",
    "recognition_medium_confidence": "Between this and the high limit Zirp wants a second read that agrees. Below it, a person has to check the plate.",
    "alpr_csf": "Fine-tunes how strongly the reader brings out letters in poor light. Leave it unless Zirp support asks you to change it.",
    "alpr_crop_padding_ratio": "How much of the car around the plate is given to the reader. Too little cuts off letters; too much makes them smaller.",
    "alpr_ocr_target_width": "Small plates are enlarged to this width before they are read. Larger is slower and rarely better.",
    "virtual_loop_detect_seconds": "How often Zirp checks whether a car has reached the trigger line. Smaller reacts faster and uses more of the processor.",
    "virtual_loop_max_plate_fraction": "Something wider than this part of the picture is not a plate but a sign or a shadow close to the camera.",
    "alpr_timeout_seconds": "If reading one picture takes longer than this, Zirp drops it and takes the next.",
    "alpr_save_debug_frames": "Stores every picture the reader worked on, so support can see why a plate was missed. Switch it on for a few minutes "
        "only: it fills the disk quickly.",
    # ------------------------------------------------------------ capture --
    "capture_repeat_gap_seconds": "Stops one waiting car from appearing many times in the list. The same plate at the same camera within this time is the same "
        "car. Raise it if you still see doubles.",
    "native_repeat_window_seconds": "Some cameras report the same car several times. Reports within this time are joined to one visit.",
    "entry_dedupe_seconds": "Two entries this close together with nearly the same plate are treated as one car read slightly differently.",
    "entry_dedupe_similarity": "How alike two plates must be to count as the same car in the rule above. 1 means exactly the same.",
    "capture_event_wait_seconds": "When a car arrives Zirp first waits this long for the camera's own sharp picture, then uses the live picture instead.",
    "recognition_consensus_window_seconds": "Reads of one car within this time are compared with each other to choose the best.",
    "recognition_absence_reset_seconds": "When no car has been seen for this long, the lane is empty and the next car is a new one. Too small can count one car twice.",
    "recognition_departure_check_seconds": "How often Zirp looks whether the car at the barrier has gone.",
    "local_alpr_cooldown_seconds": "The rest between two reads by Zirp on one camera. Raise it on a slow computer. 0 means no rest.",
    "live_plate_fresh_seconds": "How long Live Gates keeps showing a plate after it was last seen.",
    "outbox_max_action_age_seconds": "A safety rule. If a read arrives late, for example after a network fault, it is still stored but does not open "
        "the barrier, because another car may be there now.",
    "record_retention_days": "Plate reads, decisions and automatic barrier openings older than this are deleted with their photos, to save space. "
        "Visits, payments, receipts and manual openings stay. So does everything of a visit that is still open, not fully paid, opened by hand or "
        "with a payment that did not match. The plate accuracy report cannot look further back. Check your own rules on how long photos may be kept.",
    "media_retention_days": "Photos that no plate read uses, for example from a read that was not stored. The photos of a stored read stay as long as the read.",
    # -------------------------------------------------------------- video --
    "detect_fps": "How many pictures a second Zirp searches for a plate, per camera. More catches fast cars and uses more of the processor.",
    "recognition_sample_fps": "How many live pictures a second reach the reader. Keep it equal to or above the number searched.",
    "recognition_detect_width": "Pictures are made this wide before the search. Wider finds plates further away but is slower.",
    "live_mjpeg_fps": "How smooth the live view is. It does not change how plates are read. Lower it on a slow network.",
    "ffmpeg_profile": "How video streams are opened. LOW_LATENCY_LAN suits cameras on your own network. Leave it unless support asks.",
    "rtsp_transport": "How video travels from the camera. TCP is reliable. UDP can be quicker but shows broken pictures on a weak network.",
    "mediamtx_browser_base_url": "Fill it in only if browsers reach the live video through another address than this server's own.",
    "stale_stream_seconds": "When the newest picture is older than this, the live view says that the video stopped.",
    "stream_read_timeout_seconds": "If a camera sends nothing for this long, Zirp reconnects to it.",
    "snapshot_cache_seconds": "Two screens asking for a still at nearly the same moment get the same picture, so the camera is asked once. 0 always asks the camera.",
    "recognition_stale_frame_ms": "Pictures older than this are not read, so an old car is never taken for the one at the barrier now.",
    "recognition_frame_age_alarm_ms": "Only a warning in the logs and on the health page that recognition is falling behind.",
    # ----------------------------------------------------------- pipeline --
    "media_gateway_enabled": "One shared connection to each camera that feeds the live view and the reader. An installed Zirp needs it on.",
    "media_gateway_camera_ids": "For testing the gateway with a few cameras first. Empty: every camera uses it.",
    "live_view_provider": "Where the live picture comes from. An installed Zirp uses the video gateway.",
    "webrtc_live_enabled": "Shows live video with almost no delay. Switch it off if browsers show a black picture; the slower view is used then.",
    "native_alpr_enabled": "Many cameras read plates themselves. On: Zirp uses those reads too. Off: only Zirp's own reader counts.",
    "fastalpr_new_pipeline_enabled": "Zirp's own plate reader, working on the live video. Off: plates come only from the cameras, and cameras that "
        "can't read plates give none.",
    # ------------------------------------------------------------ cameras --
    "default_camera_password": "When you add a camera without typing a password, Zirp tries this one. Kept on this server and never shown again.",
    "default_hvx_sdk_port": "The port filled in for new cameras of the built-in SDK type. 30000 is their factory value.",
    "hvx_host_url": "Where Zirp finds its own small camera service on this computer. Leave it unless support moved that service.",
    "request_timeout_seconds": "How long Zirp waits for a normal answer from a camera. Raise it for cameras on a slow link.",
    "hvx_connect_http_timeout_seconds": "Signing in to a camera can take longer than other questions. This is the limit for that.",
    "camera_tcp_probe_seconds": "When you search the network for cameras, each address gets this long to answer.",
    "rtsp_probe_timeout_seconds": "How long \"Test stream\" waits for a first picture.",
    "camera_event_poll_seconds": "How often Zirp fetches new plate events from the cameras. Smaller reacts faster and asks more of the cameras.",
    "parking_event_poll_seconds": "How often waiting parking events are handled. Smaller opens the barrier a little sooner.",
    # -------------------------------------------------------------- gates --
    "gate_physical_control_enabled": "The main switch for real barriers. Off: Zirp reads, charges and records, but another system or a person moves "
        "the barriers. Switch it on only when Zirp is the one that should move them.",
    "gpio_index": "Which output of the camera is wired to the barrier. The installer knows it from the wiring. 0 is the first output.",
    "gpio_pulse_ms": "How long the output is switched on to open the barrier. Too short and the barrier does not react; 500 suits most.",
    "board_tcp_port": "The network port of a separate barrier control board, when there is one.",
    "board_tcp_frame": "The language the control board understands. It must match the board; the installer chooses it once.",
    "board_tcp_timeout_seconds": "How long Zirp waits for the control board. The barrier opens as soon as the camera's own output works, so this rarely slows a lane.",
    "loop_board_enabled": "Ground loops notice a car standing on them. Switch this on when their board sends that to Zirp over the network.",
    "loop_board_bind": "Which of this computer's network addresses listens to the loop boards. 0.0.0.0 means all of them.",
    "loop_board_port": "The port the loop boards send to. It must be the same on the boards.",
    "coil_gpio_index": "Which input of the camera is wired to the ground loop. Zirp starts with this one and learns the right one by itself.",
    "coil_active_value": "What the input says when a car stands on the loop: 1 for most wiring, 0 when it is wired the other way round.",
    "coil_poll_indexes": "The inputs Zirp looks at while it is learning which one is the loop. Fewer is faster.",
    "led_udp_port": "The port of the text display beside the lane.",
    "led_udp_local_port": "The port Zirp sends from. Some displays only listen to one certain port.",
    "manual_open_capture_window_seconds": "When someone opens the barrier by hand, Zirp looks for a car read within this time and puts its photo in the record.",
    "manual_open_uncommanded_window_seconds": "A barrier that moves within this time after Zirp's own command is normal. Later than that, it is recorded as opened by someone else.",
    # ------------------------------------------------------------- system --
    "log_level": "How much Zirp writes to its log files. Info is right for daily use. Debug writes everything and is for finding a fault.",
    "log_max_bytes": "When a log file reaches this size, a new one is started.",
    "log_backup_count": "How many old log files are kept before the oldest is deleted.",
    "pipeline_watchdog_seconds": "Zirp checks its cameras and services this often and restarts what stopped. 0 switches the checks off, which is not advised.",
    "watchdog_frame_stale_seconds": "A camera that should be sending video but has sent nothing for this long is restarted.",
    "recognition_worker_stall_seconds": "When the reader has not finished anything for this long while cars are waiting, it counts as stuck and is reported.",
    "recognition_max_concurrency": "How many pictures are read side by side. More helps only on a computer with many processor cores.",
    "recognition_model_threads": "How many processor cores one read may use. 0 lets Zirp choose, which is right for almost every computer.",
    # ----------------------------------------------------------- database --
    "db_pool_size": "How many connections to PostgreSQL each Zirp service keeps ready. Raise it only when the logs say that Zirp waited for a connection.",
    "db_max_overflow": "How many more connections may be opened for a moment when it is busy.",
    "db_pool_timeout_seconds": "How long a request waits when all connections are in use before it gives an error.",
    "db_connect_timeout_seconds": "How long Zirp tries to reach the database server before it reports that it can't.",
    "db_statement_timeout_ms": "PostgreSQL stops a query that runs longer than this, so one slow report can't hold up the lanes.",
    "db_idle_in_transaction_timeout_ms": "PostgreSQL closes a connection that keeps records locked and does nothing for this long.",
    "db_keepalives_idle_seconds": "After this much silence Zirp checks that the database is still there. It finds a pulled cable sooner.",
    "db_keepalives_interval_seconds": "The time between two such checks when no answer comes.",
    "db_keepalives_count": "After this many checks without an answer the connection is given up and made again.",
    "db_sslmode": "Encrypts the traffic between this server and the database. It matters when the database is on another computer. The verify choices "
        "also need a certificate on the database server.",
}


# The same in Kiswahili for the services a site sets up itself. The technical
# settings under Advanced are explained in English only.
HELP_SW: dict[str, str] = {
    "alerts_email_provider": "Huduma inayobeba barua pepe za Zirp. Resend ni rahisi: fungua akaunti ya bure resend.com, thibitisha hapo kwamba "
        "domain ni yako, kisha bandika ufunguo mmoja hapa. Chagua seva ya barua kutuma kupitia akaunti uliyonayo tayari, kama Gmail au ya kampuni yako. "
        "Sehemu za chaguo lako pekee ndizo huonekana na kutumika.",
    "alerts_resend_api_key": "Ufunguo unaoiruhusu Zirp kutuma kutoka akaunti yako ya Resend. Kwenye resend.com fungua API Keys, tengeneza wenye "
        "\"Sending access\", unakili na uubandike hapa. Huhifadhiwa kwenye seva hii na hauonyeshwi tena. Ukivuja, ufute Resend na ubandike mpya.",
    "alerts_smtp_from": "Anwani ambayo watu huona kama mtumaji. Kwa Resend, domain yake lazima ithibitishwe resend.com/domains; kabla ya hapo "
        "onboarding@resend.dev hufanya kazi, lakini kwa barua kwenda anwani yako ya Resend pekee. Kwa seva ya barua tumia anwani ya akaunti hiyo.",
    "alerts_email_from_name": "Jina ambalo watu huona kando ya anwani, kwa mfano jina la maegesho yako. Ikiwa tupu: anwani pekee huonekana.",
    "alerts_smtp_host": "Seva ya kutuma (SMTP) ya mtoa huduma wako wa barua pepe. Gmail: smtp.gmail.com. Microsoft 365: smtp.office365.com. "
        "Ukurasa wa msaada wa mtoa huduma wako huitaja.",
    "alerts_smtp_port": "Mlango wa seva ya barua. 587 ni sahihi kwa wengi, pamoja na STARTTLS. 465 imesimbwa tangu mwanzo: chagua SSL.",
    "alerts_smtp_security": "Jinsi muunganisho unavyosimbwa kabla ya nenosiri kutumwa. STARTTLS huenda na mlango 587, SSL na mlango 465. \"None\" ni kwa seva ya zamani tu kwenye mtandao wako isiyoweza kusimba.",
    "alerts_smtp_starttls": "Husimba muunganisho kabla ya nenosiri kutumwa. Iache imewashwa. Izime tu kwa seva ya zamani kwenye mtandao wako isiyoweza kusimba.",
    "alerts_smtp_verify_certificate": "Huhakikisha Zirp inaongea na seva halisi ya barua kabla ya kutuma nenosiri. Iache imewashwa. Izime tu kwa seva yako "
        "mwenyewe yenye cheti ulichotengeneza.",
    "alerts_smtp_username": "Kwa kawaida ni anwani nzima ya barua pepe ya akaunti. Iache tupu kama seva yako haihitaji kuingia.",
    "alerts_smtp_password": "Nenosiri la akaunti hiyo ya barua. Gmail na Outlook hazikubali nenosiri lako la kawaida hapa: tengeneza \"app password\" kwenye "
        "ukurasa wa usalama wa akaunti na uibandike hapa.",
    "alerts_sms_provider": "Nani anatuma SMS. Africa's Talking iko tayari kutumika ukiwa na akaunti. Custom hutuma kwenye anwani ya kampuni nyingine yoyote, "
        "kwa ujumbe unaouandika hapa chini.",
    "alerts_africastalking_username": "Jina la mtumiaji la programu yako ya Africa's Talking, linaloonekana kwenye dashibodi yao. \"sandbox\" ni akaunti ya "
        "majaribio na haitumi SMS halisi.",
    "alerts_africastalking_api_key": "Utengeneze kwenye dashibodi ya Africa's Talking chini ya Settings, API Key. Huhifadhiwa kwenye seva hii na hauonyeshwi tena.",
    "alerts_africastalking_sender_id": "Jina ambalo watu huona badala ya namba ya simu, kwa mfano jina la maegesho yako. Kampuni ya SMS lazima ilikubali kwanza; "
        "kabla ya hapo iache tupu, la sivyo ujumbe hukataliwa.",
    "alerts_africastalking_base_url": "Anwani ya wavuti ambayo Zirp hutumia. Ibadilishe tu kutumia anwani yao ya majaribio (sandbox).",
    "alerts_sms_custom_url": "Anwani ambayo kampuni yako ya SMS inatoa kwa kutuma ujumbe. Lazima ianze na https:// ukituma ufunguo pia.",
    "alerts_sms_custom_token": "Ufunguo ambao kampuni yako ya SMS inahitaji, kama wanavyouonyesha kwa Authorization header, mara nyingi ukianza na \"Bearer\". "
        "Huhifadhiwa kwenye seva hii na hauonyeshwi tena.",
    "alerts_sms_custom_body": "Kile ambacho Zirp hutuma, kwa muundo ambao kampuni yako ya SMS inaeleza. Zirp huweka namba ya simu, ujumbe na jina la mtumaji "
        "mahali pa {to}, {message} na {sender}.",
    "ai_enabled": "Zirp isipokuwa na uhakika na namba, huiomba AI ya Google isome picha hiyo hiyo. Jibu huonekana kando ya namba kwenye ukurasa wa Detections "
        "na Live Gates, kumsaidia mtu kuamua. Haibadilishi kamwe namba, ada wala kizuizi. Inahitaji ufunguo, intaneti na ruhusa iliyo hapa chini.",
    "gemini_api_key": "Utengeneze aistudio.google.com/apikey kwa akaunti ya Google na uubandike hapa. Kisha bonyeza Test the AI. Huhifadhiwa kwenye seva hii "
        "na hauonyeshwi tena.",
    "ai_model": "Modeli ya Google inayojibu. Iliyojazwa ni ya haraka na nafuu. Ibadilishe tu jaribio likisema Google haitoi tena; majina ya sasa yako "
        "ai.google.dev/gemini-api/docs/models.",
    "ai_data_treatment_accepted": "Picha za namba halisi za magari ni taarifa binafsi. Hii ikiwa imezimwa, hakuna gari halisi linalotumwa, hivyo AI hufanya kazi "
        "kwa jaribio pekee. Iwashe eneo lako likikubali; mpango wa kulipia wa Google hauruhusu picha kutumika kufundisha AI yao.",
    "ai_send_vehicle_image": "Ikizimwa: kipande cha namba pekee hutumwa. Ikiwashwa: picha ndogo ya gari zima hutumwa pia, na AI hutaja aina na rangi yake. "
        "Hutumia zaidi mgao wako wa Google.",
    "ai_low_confidence_below": "Zirp hupa kila usomaji kiwango cha uhakika kati ya 0 na 1. Chini ya namba hii huiuliza AI. Kubwa zaidi huuliza mara nyingi; "
        "0 huuliza tu kamera na Zirp zinapotofautiana.",
    "ai_daily_request_cap": "Breki ya gharama. Baada ya maswali haya Zirp huacha kuuliza hadi siku inayofuata (usiku wa manane UTC). 0 husimamisha maswali yote.",
}
