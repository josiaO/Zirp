"""Fold-out help of the settings tabs drawn by the desktop, in English and Kiswahili.

``HELP[tab][label on screen]`` is (English, Kiswahili). Integrations and Advanced
bring their own help from the server (app/services/settings_help.py). A test
fails when a setting on one of these tabs has no help.
"""

from __future__ import annotations

_T: dict[str, dict[str, tuple[str, str]]] = {
    "site": {
        "Appearance (this computer)": (
            "The colours of Zirp on this computer only. Other computers keep their own.",
            "Rangi za Zirp kwenye kompyuta hii pekee. Kompyuta nyingine hubaki na zake."),
        "Highlight colour (Cyber)": (
            "The bright colour of buttons and lines when the appearance is Cyber. For this computer only.",
            "Rangi angavu ya vitufe na mistari mwonekano ukiwa Cyber. Kwa kompyuta hii pekee."),
        "Site name": (
            "The name of your car park. It is printed at the top of tickets and receipts and shown on the driver's payment page.",
            "Jina la maegesho yako. Huchapishwa juu ya tiketi na risiti na huonekana kwenye ukurasa wa malipo wa dereva."),
        "Timezone (IANA)": (
            "The clock of your site, for example Africa/Dar_es_Salaam. Day and night fees change at this local time, and all printed times use it.",
            "Saa ya eneo lako, kwa mfano Africa/Dar_es_Salaam. Ada za mchana na usiku hubadilika kwa saa hii, na nyakati zote zinazochapishwa huitumia."),
        "Currency (ISO 4217)": (
            "The three letters of your money, for example TZS. The tariff uses it too, so it is set only here. Visits already started keep the old one.",
            "Herufi tatu za fedha yako, kwa mfano TZS. Viwango vya ada huitumia pia, hivyo huwekwa hapa tu. Magari yaliyokwisha ingia hubaki na ya zamani."),
        "Decimal places in money": (
            "0 for shillings. 2 for money with cents, such as dollars.",
            "0 kwa shilingi. 2 kwa fedha yenye senti, kama dola."),
        "Language for drivers": (
            "The language of the payment page and the payment kiosk. Drivers can still switch it themselves. The printed ticket has its own choice under Tickets.",
            "Lugha ya ukurasa wa malipo na kioski. Dereva bado anaweza kuibadilisha mwenyewe. Tiketi ina chaguo lake chini ya Tiketi."),
        "Date format": (
            "How dates are written on tickets, receipts, the payment page and alerts.",
            "Jinsi tarehe zinavyoandikwa kwenye tiketi, risiti, ukurasa wa malipo na tahadhari."),
        "Time format": (
            "How times are written on tickets, receipts, the payment page and alerts. The last choice uses AM and PM.",
            "Jinsi saa zinavyoandikwa kwenye tiketi, risiti, ukurasa wa malipo na tahadhari. Chaguo la mwisho hutumia AM na PM."),
        "Plate validation": (
            "The form a number plate has in your country. Zirp uses it to spot misreads. Foreign plates are still read; a person may have to check them. "
            "Choose Any plate if many foreign cars come.",
            "Muundo wa namba za magari nchini kwako. Zirp huutumia kutambua usomaji usio sahihi. Namba za nje bado husomwa; huenda mtu akahitaji kuzihakiki. "
            "Chagua Any plate kama magari mengi ya nje huja."),
        "Public receipt URL (QR scans)": (
            "The address inside the QR code on every ticket. A driver's phone must be able to open it: use your internet address if you have one, "
            "otherwise this server's address on your own Wi-Fi. Wrong, and no QR code works.",
            "Anwani iliyo ndani ya QR ya kila tiketi. Simu ya dereva lazima iweze kuifungua: tumia anwani yako ya intaneti kama unayo, "
            "la sivyo anwani ya seva hii kwenye Wi-Fi yako. Ikikosewa, QR hazifanyi kazi."),
        "Support contact": (
            "A phone number or e-mail address shown on the driver's payment page under \"Need help?\". The ticket has its own help phone under Tickets.",
            "Namba ya simu au barua pepe inayoonekana kwenye ukurasa wa malipo wa dereva chini ya \"Unahitaji msaada?\". Tiketi ina simu yake ya msaada chini ya Tiketi."),
        "Parking spaces": (
            "How many cars fit. The Manager view then shows how full the site is. Not set: only the number of cars inside. It never stops a car.",
            "Magari mangapi yanatosha. Mwonekano wa Meneja huonyesha eneo limejaa kiasi gani. Bila kuwekwa: idadi ya magari tu. Haizuii gari kamwe."),
        "Long stay after": (
            "A paying visitor's car inside longer than this is listed for the manager as \"entry without exit\". Nothing happens to the visit itself.",
            "Gari la mgeni anayelipa likikaa ndani zaidi ya muda huu huorodheshwa kwa meneja kama \"kuingia bila kutoka\". Ziara yenyewe haibadiliki."),
    },
    "parking": {
        "Entry receipt": (
            "What happens between printing the ticket and opening the entry barrier. An installed site always waits until the ticket is taken, so that "
            "no car enters without one; staff can still let a car in without a ticket and give the reason.",
            "Kinachotokea kati ya kuchapisha tiketi na kufungua kizuizi cha kuingia. Eneo lililosakinishwa husubiri tiketi ichukuliwe, ili gari lisiingie "
            "bila tiketi; mhudumu bado anaweza kuruhusu gari bila tiketi na kutoa sababu."),
        "Exit stays closed until the visit is paid": (
            "An installed site always works this way. A free visit, a subscriber, or a person opening by hand with a reason can still leave.",
            "Eneo lililosakinishwa hufanya hivi siku zote. Ziara ya bure, mwanachama, au kufungua kwa mkono kwa sababu bado huruhusiwa kutoka."),
        "Payment kiosks may take cash": (
            "Off: the cash button disappears from every kiosk and the server refuses cash from them. Attendants can still take cash at the desk.",
            "Ikizimwa: kitufe cha fedha taslimu huondoka kwenye kila kioski na seva hukataa fedha kutoka kwao. Wahudumu bado wanaweza kupokea fedha mezani."),
        "Time to leave after paying": (
            "A paid driver has this long to reach the exit. After that, more parking time is charged. Allow for the walk to the car.",
            "Dereva aliyelipa ana muda huu kufika kwenye mlango wa kutoka. Baada ya hapo muda zaidi hutozwa. Zingatia muda wa kutembea hadi kwenye gari."),
        "Wait for car to pass barrier": (
            "On a lane without a passage sensor, Zirp counts the car as passed this long after the barrier opened. 0 waits for a sensor for ever; "
            "use it only when every lane has one.",
            "Kwenye njia isiyo na kihisi cha kupita, Zirp huhesabu gari limepita baada ya muda huu tangu kizuizi kifunguke. 0 husubiri kihisi bila kikomo; "
            "itumie tu kama kila njia ina kihisi."),
        "Clear unfinished entries after": (
            "A car that was read at the entry but never went in, because the driver turned back. After this time its visit is cancelled. 0 never cancels, "
            "which is the safe choice.",
            "Gari lililosomwa mlangoni lakini halikuingia, kwa sababu dereva aligeuka. Baada ya muda huu ziara yake hufutwa. 0 haifuti kamwe, "
            "na ndiyo chaguo salama."),
        "Text on the exit display": (
            "Shown on the text display at the exit when a car still has to pay. The words amount and currency in curly brackets are replaced by the real "
            "ones. The display shows 16 characters. Empty shows nothing. Used only while Zirp moves the barriers.",
            "Huonekana kwenye skrini ya maandishi ya mlango wa kutoka gari likiwa bado halijalipa. Maneno amount na currency kwenye mabano hubadilishwa na ya "
            "kweli. Skrini huonyesha herufi 16. Ikiwa tupu haionyeshi kitu. Hutumika tu Zirp inapoendesha vizuizi."),
        "Ticket-taken signal": (
            "Whether this printer reports that a driver has taken the ticket. Print test ticket checks it with real paper. "
            "The rule 'wait until the driver takes it' opens the gate by itself only when this works.",
            "Kama printa hii inaripoti dereva akichukua tiketi. Chapisha tiketi ya majaribio hukagua kwa karatasi halisi. "
            "Kanuni ya 'subiri dereva aichukue' hufungua geti yenyewe tu hii ikifanya kazi."),
        "Alert when a ticket is not taken after": (
            "The computer sounds and shows a red line when a ticket hangs in the printer this long. 0 turns it off. "
            "It needs a printer whose ticket-taken signal works.",
            "Kompyuta hutoa mlio na kuonyesha mstari mwekundu tiketi ikining'inia kwenye printa kwa muda huu. 0 huzima. "
            "Inahitaji printa ambayo ishara yake ya tiketi kuchukuliwa inafanya kazi."),
        "Alert when the paper is almost finished": (
            "An amber line and a sound now and then, so that a new roll is ready in time. It works after a test ticket, "
            "with a printer that has this sensor. Turn it off if yours warns with a full roll.",
            "Mstari wa rangi ya kahawia na mlio mara chache, ili karatasi mpya iwe tayari kwa wakati. Hufanya kazi baada ya tiketi ya majaribio, "
            "kwa printa yenye kihisi hiki. Kizime kama yako inaonya wakati karatasi imejaa."),
        "Ticket and receipt printer": (
            "The printer for entry tickets. USB and Windows printers appear in the list when they are installed on the server. Choose Network printer for one "
            "with its own network address, typed under Integrations. File only prints nothing.",
            "Printa ya tiketi za kuingia. Printa za USB na Windows huonekana kwenye orodha zikisakinishwa kwenye seva. Chagua Network printer kwa printa yenye "
            "anwani yake ya mtandao, iliyoandikwa chini ya Miunganisho. File only haichapishi kitu."),
    },
    "tariff": {
        "Currency": (
            "The money this tariff charges in. It is changed on the Site tab, so that the whole site uses one currency.",
            "Fedha ambayo viwango hivi hutoza. Hubadilishwa kwenye kichupo cha Eneo, ili eneo lote litumie fedha moja."),
        "Day starts": ("From this time the day prices apply.", "Kuanzia saa hii bei za mchana hutumika."),
        "Day ends": ("From this time the night prices apply, until the day starts again.",
                     "Kuanzia saa hii bei za usiku hutumika, hadi mchana uanze tena."),
        "Free daytime (minutes)": (
            "A car that leaves in the daytime within this time pays nothing.",
            "Gari linaloondoka mchana ndani ya muda huu halilipi kitu."),
        "Free night (minutes)": (
            "A car that leaves at night within this time pays nothing.",
            "Gari linaloondoka usiku ndani ya muda huu halilipi kitu."),
        "Day block (minutes)": (
            "Parking is sold in pieces of this length during the day. A started piece counts as a whole one.",
            "Maegesho huuzwa kwa vipande vya urefu huu mchana. Kipande kilichoanza huhesabiwa kizima."),
        "Night block (minutes)": (
            "The same at night.", "Vivyo hivyo usiku."),
        "Fee per day block": ("The price of one daytime piece.", "Bei ya kipande kimoja cha mchana."),
        "Fee per night block": ("The price of one night piece.", "Bei ya kipande kimoja cha usiku."),
        "Day maximum": (
            "One day period never costs more than this. 0 means no maximum.",
            "Kipindi kimoja cha mchana hakizidi kiasi hiki. 0 maana yake hakuna kikomo."),
        "Night maximum": (
            "One night period never costs more than this. 0 means no maximum.",
            "Kipindi kimoja cha usiku hakizidi kiasi hiki. 0 maana yake hakuna kikomo."),
        "Fee per full day": (
            "For every full 24 hours of a long stay this price is used; the rest is charged in pieces.",
            "Kwa kila saa 24 kamili za kukaa muda mrefu bei hii hutumika; muda uliobaki hutozwa kwa vipande."),
        "Entry (site time)": ("When the example car came in. Nothing is saved.", "Muda gari la mfano lilipoingia. Hakuna kinachohifadhiwa."),
        "Exit (site time)": ("When the example car leaves. Nothing is saved.", "Muda gari la mfano linapotoka. Hakuna kinachohifadhiwa."),
        "Vehicle class": ("Leave it as it is unless your site has more than one tariff.", "Iache ilivyo isipokuwa eneo lako lina viwango zaidi ya kimoja."),
    },
    "tickets": {
        "Language": ("The language printed on the ticket. Both prints English and Kiswahili together.",
                     "Lugha inayochapishwa kwenye tiketi. Chaguo la zote mbili huchapisha Kiingereza na Kiswahili pamoja."),
        "Paper": ("The width of the paper roll in the printer. If lines break or run off the edge, choose the other one.",
                  "Upana wa karatasi kwenye printa. Mistari ikikatika au kutoka nje, chagua nyingine."),
        "Ticket size": (
            "Small saves paper. Large prints taller words and a bigger QR code. Both fit a 58 mm and an 80 mm roll.",
            "Ndogo huokoa karatasi. Kubwa huchapisha maneno marefu zaidi na QR kubwa zaidi. Zote hutosha kwenye karatasi ya mm 58 na ya mm 80."),
        "Blank paper before the cut": (
            "How far the paper is pushed out before it is cut. Raise it when the last words come out on the next car's ticket. Lower it when there "
            "is too much white at the end.",
            "Karatasi inasukumwa kiasi gani kabla ya kukatwa. Ongeza kama maneno ya mwisho yanatoka kwenye tiketi ya gari linalofuata. Punguza "
            "kama kuna nafasi nyeupe nyingi mwishoni."),
        "Lines under the name": ("Up to three lines of your own under the site name, such as the address or tax number.",
                                 "Hadi mistari mitatu yako chini ya jina la eneo, kama anwani au namba ya mlipakodi."),
        "Lines at the bottom": ("Up to three lines at the end of the ticket, such as a thank-you or the price of a lost ticket.",
                                "Hadi mistari mitatu mwishoni mwa tiketi, kama shukrani au bei ya tiketi iliyopotea."),
        "Help phone": ("A phone number printed on the ticket for drivers who need help. Empty prints none.",
                       "Namba ya simu inayochapishwa kwenye tiketi kwa madereva wanaohitaji msaada. Ikiwa tupu haichapishwi."),
        "Show the parking rate": ("Prints what parking costs, from the Tariffs tab.", "Huchapisha gharama ya maegesho, kutoka kwenye kichupo cha Viwango."),
        "Show the entry gate": ("Prints which gate the car came in through.", "Huchapisha mlango ambao gari liliingilia."),
        "Show the ticket reference (for typing at the kiosk)": (
            "A short code the driver can type at the kiosk when the QR code can't be scanned. Keep it on.",
            "Msimbo mfupi ambao dereva anaweza kuandika kwenye kioski QR isiposomeka. Uache umewashwa."),
        "Show the \"scan it at the exit\" line": (
            "Tells drivers to scan the ticket at the exit if the camera did not read the plate. Off makes the ticket shorter.",
            "Huwaeleza madereva wachanganue tiketi getini kamera isiposoma namba. Ikizimwa tiketi inakuwa fupi zaidi."),
    },
    "recognition": {
        "Who triggers the pictures": (
            "Who tells the camera to take the picture of a car. Choose another parking system while an older system still runs the lanes: "
            "Zirp then only reads. Choose Zirp when Zirp runs the lanes alone.",
            "Nani anaiambia kamera ipige picha ya gari. Chagua mfumo mwingine wakati mfumo wa zamani bado unaendesha njia: "
            "Zirp husoma tu. Chagua Zirp wakati Zirp inaendesha njia peke yake."),
        "Read each car at most twice": (
            "Zirp reads once, and a second time only when it was unsure. Fewer reads means fewer mistakes. Off reads every picture.",
            "Zirp husoma mara moja, na mara ya pili tu kama haikuwa na uhakika. Usomaji mchache una makosa machache. Ikizimwa husoma kila picha."),
        "A read is final from": (
            "How sure Zirp must be, from 0 to 1, to skip the second read.",
            "Kiwango cha uhakika, kati ya 0 na 1, ambacho Zirp inahitaji kuruka usomaji wa pili."),
        "Car has left after": (
            "When the camera has been quiet for this long, the next picture is a new car. Too short counts one car twice; too long joins two cars.",
            "Kamera ikiwa kimya kwa muda huu, picha inayofuata ni gari jipya. Mfupi mno huhesabu gari moja mara mbili; mrefu mno huunganisha magari mawili."),
        "Read a waiting car again after": (
            "A car that stands at the barrier longer than this is read once more.",
            "Gari linalosimama kwenye kizuizi zaidi ya muda huu husomwa tena mara moja."),
        "Photo on the driver's receipt page": (
            "Whether the driver sees the photo of the car on the payment page. Anyone with the ticket can open that page, so off or blurred is more private.",
            "Kama dereva ataona picha ya gari kwenye ukurasa wa malipo. Yeyote mwenye tiketi anaweza kufungua ukurasa huo, hivyo kuizima au kuifanya ukungu ni faragha zaidi."),
        "Look for plates only inside the camera's own recognition area": (
            "Uses the area drawn in the camera's own setup program. Leave it off unless that area covers the place where cars stop. "
            "The zone you draw in Zirp under Camera calibration always applies.",
            "Hutumia eneo lililochorwa kwenye programu ya kamera yenyewe. Liache limezimwa isipokuwa eneo hilo linafunika mahali magari yanaposimama. "
            "Eneo unalochora kwenye Zirp hutumika siku zote."),
        "Look for plates only when the picture moves (saves CPU)": (
            "Saves work for the computer while the lane is empty. Zirp still looks every two seconds, so a parked car is not missed.",
            "Hupunguza kazi ya kompyuta njia ikiwa tupu. Zirp bado huangalia kila sekunde mbili, hivyo gari lililosimama halikosekani."),
    },
    "payments": {
        "Mobile money": (
            "Off: phones can't pay; cash and kiosks still work. Test money: the payment page works but nobody is charged, ClickPesa is not used, "
            "and the exit still opens. ClickPesa: real money, and Zirp waits for ClickPesa to confirm it.",
            "Ikizimwa: simu haziwezi kulipa; fedha taslimu na kioski bado hufanya kazi. Pesa za majaribio: ukurasa wa malipo hufanya kazi lakini "
            "hakuna anayetozwa, ClickPesa haitumiki, na geti la kutoka bado hufunguka. ClickPesa: pesa halisi, na Zirp husubiri ClickPesa ithibitishe."),
        "Offer bank payment with a control number": (
            "Drivers can also ask for a control number and pay it at a bank. ClickPesa must have switched on BillPay for your account. "
            "Pay one small amount yourself first.",
            "Madereva wanaweza pia kuomba namba ya malipo na kuilipa benki. ClickPesa lazima iwe imewasha BillPay kwenye akaunti yako. "
            "Lipa kwanza kiasi kidogo wewe mwenyewe."),
        "Client ID": ("From your ClickPesa dashboard, under your application.", "Kutoka kwenye dashibodi yako ya ClickPesa, chini ya programu yako."),
        "API key": ("From the same place at ClickPesa. Kept on the server and never shown again. Empty keeps the saved one.",
                    "Kutoka mahali hapo hapo ClickPesa. Huhifadhiwa kwenye seva na haionyeshwi tena. Ikiwa tupu iliyohifadhiwa hubaki."),
        "Checksum key (webhooks)": (
            "Lets Zirp check that a message about a payment really comes from ClickPesa. Switch on the checksum at ClickPesa and paste the key here.",
            "Huiwezesha Zirp kuthibitisha kwamba ujumbe wa malipo unatoka ClickPesa kweli. Washa checksum kwenye ClickPesa na ubandike ufunguo hapa."),
        "ClickPesa address": ("The web address of ClickPesa. Leave it unless ClickPesa tells you to change it.",
                              "Anwani ya wavuti ya ClickPesa. Iache isipokuwa ClickPesa wakikuambia uibadilishe."),
        "Callback address for ClickPesa": (
            "Copy it into the ClickPesa dashboard, as the payment webhook. It appears when a public address is saved under Internet access.",
            "Inakili kwenye dashibodi ya ClickPesa kama webhook ya malipo. Huonekana baada ya kuhifadhi anwani ya umma chini ya Internet access."),
        "Collect real money with ClickPesa": (
            "Off: the keys are saved but no driver is charged. ClickPesa has no practice mode, so on means real money.",
            "Ikizimwa: funguo zimehifadhiwa lakini hakuna dereva anayetozwa. ClickPesa haina hali ya majaribio, hivyo kuwasha ni fedha halisi."),
        "I confirm this site is ready to take real payments": (
            "A second lock against taking money by mistake. Both boxes must be ticked before the first real payment.",
            "Kufuli la pili dhidi ya kutoza kwa bahati mbaya. Visanduku vyote viwili lazima viwekwe alama kabla ya malipo halisi ya kwanza."),
    },
    "alerts": {
        "Send alerts": (
            "The main switch. Off: nobody receives a message, but everything is still recorded and shown on this computer.",
            "Swichi kuu. Ikizimwa: hakuna anayepokea ujumbe, lakini kila kitu bado hurekodiwa na kuonekana kwenye kompyuta hii."),
        "Also alert on free (zero-fee) exits": (
            "When someone opens a barrier by hand for a car that owes nothing. Switch it off if you get too many messages.",
            "Mtu anapofungua kizuizi kwa mkono kwa gari lisilodaiwa. Izime kama unapata ujumbe mwingi mno."),
        "Also alert when a gate command fails": (
            "When Zirp or a person tried to open a barrier and it did not react. Useful for whoever repairs the lanes.",
            "Zirp au mtu alipojaribu kufungua kizuizi na hakikuitikia. Inafaa kwa anayetengeneza njia."),
        "Recipients": (
            "Who receives the messages. Choose how, then type the number or address and a name. Switch one off to pause it without losing it. "
            "Send test uses what is typed in the row. These people also hear about new subscription applications.",
            "Nani anapokea ujumbe. Chagua njia, kisha andika namba au anwani na jina. Zima mstari ili kuusitisha bila kuufuta. "
            "Jaribio hutumia kilichoandikwa kwenye mstari. Watu hawa pia huarifiwa kuhusu maombi mapya ya uanachama."),
    },
    "digest": {
        "Every day": (
            "One e-mail a day about the day before. If the server is off at the chosen time, it goes out later the same day.",
            "Barua pepe moja kwa siku kuhusu siku iliyotangulia. Seva ikiwa imezimwa kwa wakati uliochaguliwa, hutumwa baadaye siku hiyo hiyo."),
        "Every week": (
            "One e-mail a week about the seven days before, compared with the seven days before those.",
            "Barua pepe moja kwa wiki kuhusu siku saba zilizotangulia, ikilinganishwa na siku saba kabla ya hizo."),
        "Send at": (
            "By the clock of your site. The morning is best: the day before is then finished and counted.",
            "Kwa saa ya eneo lako. Asubuhi ni bora: siku iliyotangulia imekwisha na imehesabiwa."),
        "Day of the weekly one": (
            "Monday gives you the week from Monday to Sunday.",
            "Jumatatu hukupa wiki kuanzia Jumatatu hadi Jumapili."),
        "Address of the back office": (
            "Used for the link in the e-mail. Empty: this server's name. Type its network address if phones cannot find it by name. "
            "The link opens on the site's own network or over its VPN, not from the internet.",
            "Hutumika kwa kiungo kilicho kwenye barua pepe. Tupu: jina la seva hii. Andika anwani yake ya mtandao kama simu haziipati kwa jina. "
            "Kiungo hufunguka kwenye mtandao wa eneo au VPN yake, si kutoka intaneti."),
        "Digest recipients": (
            "Whoever is on this list sees what the site earned. Save first, then send a sample to look at. "
            "Zirp asks for your password, and tells the alert recipients that this list changed.",
            "Yeyote kwenye orodha hii huona mapato ya eneo. Hifadhi kwanza, kisha tuma mfano wa kuangalia. "
            "Zirp huomba nenosiri lako, na huwaarifu wapokeaji wa tahadhari kwamba orodha imebadilika."),
    },
    "access": {
        "Public address": (
            "The internet name of your payment pages, starting with https://. Tickets and payment links use it. Leave it as it is when drivers only pay "
            "at a kiosk or with cash.",
            "Jina la intaneti la kurasa zako za malipo, likianza na https://. Tiketi na viungo vya malipo hulitumia. Liache kama lilivyo ikiwa madereva "
            "hulipa kwenye kioski au kwa taslimu tu."),
        "ClickPesa callback address": (
            "Copy it into the ClickPesa dashboard, as the payment webhook. ClickPesa reports each payment there, and Zirp checks every report with ClickPesa.",
            "Inakili kwenye dashibodi ya ClickPesa kama webhook ya malipo. ClickPesa huripoti kila malipo hapo, na Zirp huthibitisha kila ripoti na ClickPesa."),
    },
    "kiosks": {
        "Look": ("Cyber is dark with bright lines. Light is easier to read when the sun shines on the kiosk.",
                 "Cyber ni nyeusi yenye mistari angavu. Light husomeka kwa urahisi jua likiangaza kioski."),
        "Talk to drivers": ("The kiosk says what to do, with your recordings or its own voice.", "Kioski husema la kufanya, kwa rekodi zako au sauti yake."),
        "Alert sounds": ("Short sounds for a touch, a success or a problem.", "Sauti fupi kwa kugusa, kufanikiwa au tatizo."),
        "Help button": ("Drivers can call an attendant from the kiosk. The call appears in Zirp on the operator's computer.",
                        "Madereva wanaweza kumwita mhudumu kutoka kwenye kioski. Wito huonekana kwenye Zirp ya mhudumu."),
        "Show the entry photo": ("Shows the photo of the car, so the driver sees that the right visit was found.",
                                 "Huonyesha picha ya gari, ili dereva aone kwamba ziara sahihi imepatikana."),
        "Drivers may type their number plate": ("For drivers without a ticket. Off: only a ticket can be used.",
                                                "Kwa madereva wasio na tiketi. Ikizimwa: tiketi pekee ndiyo hutumika."),
        "Volume": ("How loud the kiosk speaks and plays sounds.", "Sauti ya kioski ni kubwa kiasi gani."),
        "Speaking speed of the device voice": ("100 is normal. It does not change your own recordings.", "100 ni ya kawaida. Haibadilishi rekodi zako."),
        "Start screen text": ("The welcome line on the first screen.", "Mstari wa kukaribisha kwenye skrini ya kwanza."),
        "Where drivers pay (fee-check kiosks)": (
            "Only for kiosks that show the fee but take no money: tells the driver where to pay.",
            "Kwa kioski zinazoonyesha ada tu bila kupokea fedha: humweleza dereva mahali pa kulipia."),
        "Text above every receipt": ("Printed at the top of receipts from every kiosk.", "Huchapishwa juu ya risiti za kila kioski."),
        "Text below every receipt": ("Printed at the end of receipts from every kiosk.", "Huchapishwa mwishoni mwa risiti za kila kioski."),
    },
    "tools": {
        "Gate": (
            "Pick a node in the table, then the gate its cameras and barrier belong to. One gate belongs to one node. Unassign frees the gate. Revoke shuts the node out.",
            "Chagua nodi kwenye jedwali, kisha mlango wa kamera na kizuizi chake. Mlango mmoja ni wa nodi moja. Unassign huachia mlango. Revoke huifungia nodi nje."),
        "Profile": (
            "A ready-made set of modules for your kind of site. Custom lets you pick them one by one. A module that is off disappears from the menus; its records are kept.",
            "Seti iliyo tayari ya moduli kwa aina ya eneo lako. Custom hukuruhusu kuchagua moja moja. Moduli iliyozimwa hutoweka kwenye menyu; kumbukumbu zake hubaki."),
    },
    "developer": {
        "Developer mode": (
            "The switches below count only while this is on. When you finish testing switch it off, and the lanes work normally again.",
            "Swichi zilizo hapa chini hufanya kazi tu hii ikiwa imewashwa. Ukimaliza majaribio izime, na njia zitafanya kazi kama kawaida."),
        "Detailed logging": (
            "Writes every step to the log files of all Zirp services within a few seconds. For finding a fault; the files grow quickly.",
            "Huandika kila hatua kwenye faili za kumbukumbu za huduma zote za Zirp ndani ya sekunde chache. Kwa kutafuta hitilafu; faili hukua haraka."),
        "Printing": ("Off: no tickets come out, and entries that need one wait for staff.", "Ikizimwa: tiketi hazitoki, na magari yanayohitaji tiketi husubiri mhudumu."),
        "Gate opening (any)": ("Off: Zirp opens no barrier at all, not even when a person presses the button.",
                               "Ikizimwa: Zirp haifungui kizuizi chochote, hata mtu akibonyeza kitufe."),
        "Automatic gate opening": ("Off: Zirp does not open entry barriers by itself; a person still can.",
                                   "Ikizimwa: Zirp haifungui vizuizi vya kuingia yenyewe; mtu bado anaweza."),
        "Plate recognition": ("Off: Zirp's own reader stops. Plates read by the cameras still arrive.", "Ikizimwa: kisomaji cha Zirp husimama. Namba zinazosomwa na kamera bado hufika."),
        "Saving captures": ("Off: cars that are read are not stored, so no new visits start.", "Ikizimwa: magari yanayosomwa hayahifadhiwi, hivyo ziara mpya hazianzi."),
        "Camera connections": ("Off: Zirp makes no new connections to cameras.", "Ikizimwa: Zirp haiunganishi kamera mpya."),
        "Allow deleting test data": ("Unlocks the Delete buttons below. Deleted records can't be brought back.",
                                     "Hufungua vitufe vya kufuta hapa chini. Kumbukumbu zilizofutwa haziwezi kurejeshwa."),
        "Captures": ("The numbers of test captures to delete, separated by commas. Their photos go too.",
                     "Namba za picha za majaribio za kufuta, zikitenganishwa kwa koma. Picha zake hufutwa pia."),
        "Sessions": ("The numbers of test visits to delete. Their receipts and payments go too.",
                     "Namba za ziara za majaribio za kufuta. Risiti na malipo yake hufutwa pia."),
    },
    "calibration": {
        "Use the capture zone and limits below": (
            "Off: this camera reads the whole picture without any limits.", "Ikizimwa: kamera hii husoma picha nzima bila mipaka yoyote."),
        "Minimum plate width": (
            "A plate narrower than this is too far away. The car is read when it comes closer. 0 has no limit.",
            "Namba nyembamba kuliko hii iko mbali mno. Gari husomwa likikaribia. 0 haina kikomo."),
        "Minimum plate height": ("The same for the height of the plate.", "Vivyo hivyo kwa kimo cha namba."),
        "Minimum detector confidence": ("How sure Zirp must be that this is a number plate at all.", "Uhakika ambao Zirp inahitaji kwamba hii ni namba ya gari."),
        "Minimum recognition confidence": ("How sure Zirp must be of the letters and digits.", "Uhakika ambao Zirp inahitaji kuhusu herufi na tarakimu."),
        "Minimum sharpness": ("Blurred pictures score low. Use the test mode to see the numbers of real cars first.",
                              "Picha zenye ukungu hupata alama ndogo. Tumia hali ya majaribio kuona namba za magari halisi kwanza."),
        "Brightness from (0-255)": ("Pictures darker than this are not used.", "Picha zenye giza kuliko hii hazitumiki."),
        "Brightness to (255 = no limit)": ("Pictures brighter than this are not used. Headlights make plates very bright at night.",
                                           "Picha angavu kuliko hii hazitumiki. Taa za gari hufanya namba kuwa angavu sana usiku."),
        "Most glare / black allowed": ("How much of the plate may be pure white or pure black. 1 allows everything.",
                                       "Sehemu ya namba inayoweza kuwa nyeupe kabisa au nyeusi kabisa. 1 huruhusu yote."),
        "Best of up to": ("Zirp compares this many pictures of one car and keeps the best.", "Zirp hulinganisha picha hizi za gari moja na kuhifadhi bora."),
        "…within": ("How long it may take to collect those pictures. Longer makes the driver wait.", "Muda wa kukusanya picha hizo. Mrefu humfanya dereva asubiri."),
    },
}

# What each module adds, by its id. Core parts can't be switched off.
_MODULES: dict[str, tuple[str, str]] = {
    "core.identity": ("Sign-in, users and roles. Always on.", "Kuingia, watumiaji na majukumu. Imewashwa siku zote."),
    "core.sites": ("Site settings and the dashboard. Always on.", "Mipangilio ya eneo na dashibodi. Imewashwa siku zote."),
    "core.devices": ("The list of cameras and boards. Always on.", "Orodha ya kamera na bodi. Imewashwa siku zote."),
    "core.audit": ("The record of who changed what. Always on.", "Kumbukumbu ya nani alibadilisha nini. Imewashwa siku zote."),
    "media.streaming": ("Live video of the lanes.", "Video ya moja kwa moja ya njia."),
    "camera.management": ("Adding, testing and changing cameras.", "Kuongeza, kujaribu na kubadilisha kamera."),
    "recognition.alpr": ("Reading number plates. Also needed for AI second opinions.", "Kusoma namba za magari. Pia inahitajika kwa maoni ya AI."),
    "security.watchlists": ("Lists of plates to watch for.", "Orodha za namba za kufuatilia."),
    "security.alerts": ("Alerts and incidents from the watchlists.", "Tahadhari na matukio kutoka orodha za ufuatiliaji."),
    "access.gates": ("Barriers: opening, closing and their history.", "Vizuizi: kufungua, kufunga na historia yake."),
    "parking.sessions": ("Visits: when a car came, what it owes, when it left.", "Ziara: gari liliingia lini, linadaiwa nini, lilitoka lini."),
    "parking.tariffs": ("Parking prices.", "Bei za maegesho."),
    "parking.subscribers": ("Registered cars and monthly subscribers.", "Magari yaliyosajiliwa na wanachama wa kila mwezi."),
    "payments.core": ("Taking and recording payments.", "Kupokea na kurekodi malipo."),
    "payments.kiosk": ("Payments at a kiosk.", "Malipo kwenye kioski."),
    "payments.public_web": ("The payment page a driver opens with the QR code.", "Ukurasa wa malipo ambao dereva hufungua kwa QR."),
    "kiosk": ("The kiosk screens themselves.", "Skrini za kioski zenyewe."),
    "reports": ("Reports and exports.", "Ripoti na kupakua data."),
    "notifications": ("Messages to staff.", "Ujumbe kwa wafanyakazi."),
}

HELP: dict[str, dict[str, str]] = {tab: {label: pair[0] for label, pair in rows.items()} for tab, rows in _T.items()}
MODULE_HELP: dict[str, str] = {name: pair[0] for name, pair in _MODULES.items()}
KISWAHILI: dict[str, str] = {
    **{english: swahili for rows in (*_T.values(), _MODULES) for english, swahili in rows.values()},
    "Help": "Msaada", "What does this do?": "Hii hufanya nini?",
    "Site": "Eneo", "Parking rules": "Sheria za maegesho", "Tariffs": "Viwango", "Tickets": "Tiketi", "Alerts": "Tahadhari",
    "Lanes && modules": "Njia na moduli", "Developer": "Msanidi",
    "Show all help": "Onyesha msaada wote", "Hide all help": "Ficha msaada wote",
}
