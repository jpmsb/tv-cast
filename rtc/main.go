// tvcast-rtc forwards local RTP, with H.264 video and Opus audio, over WebRTC to the browser of the TV.
// Signaling over HTTP, under the key: GET / gives the page and POST /offer the answer. No system dependencies.
package main

import (
	"encoding/json"
	"flag"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"
)

const page = `<!doctype html><meta charset=utf-8>
<style>html,body{margin:0;height:100%;overflow:hidden;background:#000}
video{display:block;width:100vw;height:100vh;object-fit:contain}
#m{position:fixed;left:8px;top:8px;color:#9f9;font:22px monospace;background:#0008;padding:4px 8px}</style>
<video autoplay muted playsinline></video><div id=m>connecting...</div>
<script>
var v=document.querySelector('video'),m=document.getElementById('m');
var pc=new RTCPeerConnection({iceServers:[]});
pc.addTransceiver('video',{direction:'recvonly'});pc.addTransceiver('audio',{direction:'recvonly'});
pc.ontrack=function(e){v.srcObject=e.streams[0]||new MediaStream([e.track]);
 try{e.receiver.playoutDelayHint=0}catch(x){} try{e.receiver.jitterBufferTarget=0}catch(x){}
 v.play()};
document.onkeydown=document.onclick=function(){v.muted=false;v.play()};
pc.oniceconnectionstatechange=function(){m.textContent='ice: '+pc.iceConnectionState;if(pc.iceConnectionState=='connected'&&!Tc)Tc=performance.now();
 if(pc.iceConnectionState=='failed'||pc.iceConnectionState=='disconnected')setTimeout(function(){location.reload()},2000)};
setInterval(function(){pc.getStats().then(function(s){s.forEach(function(r){
 if(r.type=='inbound-rtp'&&r.kind=='video'){
  var jb=r.jitterBufferEmittedCount?(r.jitterBufferDelay/r.jitterBufferEmittedCount*1000).toFixed(0):'?';
  vs='fps '+(r.framesPerSecond||'?')+' | buffer '+jb+' ms | lost '+r.packetsLost+' | dropped '+(r.framesDropped||0)}
 if(r.type=='inbound-rtp'&&r.kind=='audio')as=' | sound '+(v.muted?'MUTED (press OK)':'on')+' '+Math.round(r.bytesReceived/1024)+'KB'+(r.audioLevel!=null?' level '+r.audioLevel.toFixed(2):'')});
 m.textContent=vs+as})},1000);
var vs='',as=' | no audio';
var T0=performance.now(),Tc=0;
v.addEventListener('loadeddata',function(){fetch('log?m='+encodeURIComponent('first_frame: '+Math.round(performance.now()-Tc)+' ms after connecting (page loaded '+Math.round(performance.now()-T0)+' ms ago)'))});
var S={},R={n:0,sum:0,max:0,dsum:0,dn:0,pd:0,pn:0};
fetch('log?m='+encodeURIComponent(JSON.stringify({ua:navigator.userAgent,rvfc:!!v.requestVideoFrameCallback,jbt:('jitterBufferTarget' in RTCRtpReceiver.prototype),pdh:('playoutDelayHint' in RTCRtpReceiver.prototype)})));
if(v.requestVideoFrameCallback){(function f(now,md){R.n++;
 if(md.receiveTime!=null){var d=now-md.receiveTime;R.sum+=d;if(d>R.max)R.max=d;R.has=1}
 if(md.expectedDisplayTime!=null&&md.receiveTime!=null){R.dsum+=md.expectedDisplayTime-md.receiveTime;R.dn++}
 if(md.processingDuration!=null){R.pd+=md.processingDuration*1000;R.pn++}
 v.requestVideoFrameCallback(f)})(0,{});R.n=0}
setInterval(function(){pc.getStats().then(function(s){s.forEach(function(r){
 if(r.type=='inbound-rtp'&&r.kind=='video'){S.fps=r.framesPerSecond;S.dec=r.framesDecoded;S.decms=r.framesDecoded?(r.totalDecodeTime/r.framesDecoded*1000):null;
  S.jit=r.jitter!=null?r.jitter*1000:null;S.jb=(r.jitterBufferEmittedCount?r.jitterBufferDelay/r.jitterBufferEmittedCount*1000:null);
  S.proc=(r.framesDecoded&&r.totalProcessingDelay!=null)?r.totalProcessingDelay/r.framesDecoded*1000:null;S.lost=r.packetsLost;S.nack=r.nackCount;S.pli=r.pliCount;S.dropped=r.framesDropped;S.w=r.frameWidth;S.h=r.frameHeight;
  S.ifd=(r.totalInterFrameDelay!=null&&r.framesDecoded>1)?r.totalInterFrameDelay/(r.framesDecoded-1)*1000:null}
 if(r.type=='candidate-pair'&&r.state=='succeeded'&&r.currentRoundTripTime!=null){S.rtt=r.currentRoundTripTime*1000}
 if(r.type=='inbound-rtp'&&r.kind=='audio'){S.ajit=r.jitter!=null?r.jitter*1000:null;S.ajb=(r.jitterBufferEmittedCount?r.jitterBufferDelay/r.jitterBufferEmittedCount*1000:null)}
})})},1000);
setInterval(function(){S.rv=R.has?{n:R.n,recv_to_screen_ms:+(R.sum/R.n).toFixed(1),max_ms:+R.max.toFixed(1),exp_display_ms:R.dn?+(R.dsum/R.dn).toFixed(1):null,proc_ms:R.pn?+(R.pd/R.pn).toFixed(2):null}:{n:R.n,no_receiveTime:1};R.n=0;R.sum=0;R.max=0;R.dsum=0;R.dn=0;R.pd=0;R.pn=0;
 fetch('log?m='+encodeURIComponent(JSON.stringify(S))+'&mute='+v.muted)},5000);
pc.createOffer().then(function(o){return pc.setLocalDescription(o)}).then(function(){
 return new Promise(function(ok){if(pc.iceGatheringState=='complete')return ok();
  pc.onicegatheringstatechange=function(){if(pc.iceGatheringState=='complete')ok()};setTimeout(ok,1500)})})
.then(function(){return fetch('offer',{method:'POST',body:JSON.stringify(pc.localDescription)})})
.then(function(r){return r.json()}).then(function(a){return pc.setRemoteDescription(a)})
.catch(function(e){m.textContent='error: '+e;setTimeout(function(){location.reload()},2000)});
</script>`

func main() {
	ip := flag.String("ip", "", "notebook IP that the TV can reach")
	port := flag.String("port", "8766", "HTTP port")
	vport := flag.Int("vport", 5004, "local UDP port of the video RTP")
	aport := flag.Int("aport", 5006, "local UDP port of the audio RTP")
	split := flag.Bool("split", false, "audio and video in separate MediaStreams, so the browser does not hold the video for the audio buffer")
	ctl := flag.Int("ctl", 0, "UDP port of gstrun.py for keyframe requests; 0 turns it off")
	flag.Parse()
	key := os.Getenv("TVCAST_KEY") // by environment: arguments are visible to every user in ps
	if len(key) < 16 {
		log.Fatal("TVCAST_KEY is missing or too short")
	}
	root := "/" + key + "/"

	astream := "tvcast"
	if *split {
		astream = "tvcast-audio"
	}
	vtrack, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{
		MimeType: webrtc.MimeTypeH264, ClockRate: 90000,
		SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f"}, "video", "tvcast")
	if err != nil {
		log.Fatal(err)
	}
	atrack, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{
		MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2,
		SDPFmtpLine: "minptime=10;useinbandfec=1"}, "audio", astream)
	if err != nil {
		log.Fatal(err)
	}
	var nv, na, nk atomic.Int64
	var kc *net.UDPConn
	if *ctl > 0 {
		kc, _ = net.DialUDP("udp4", nil, &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: *ctl})
	}
	keyframe := func(why string) {
		if kc != nil {
			kc.Write([]byte("K"))
			nk.Add(1)
			log.Println("keyframe requested:", why)
		}
	}
	forward := func(port int, t *webrtc.TrackLocalStaticRTP, n *atomic.Int64) {
		c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: port})
		if err != nil {
			log.Fatal(err)
		}
		c.SetReadBuffer(1 << 20)
		go func() {
			b := make([]byte, 1600)
			for {
				k, _, err := c.ReadFromUDP(b)
				if err != nil {
					return
				}
				n.Add(1)
				t.Write(b[:k])
			}
		}()
	}
	forward(*vport, vtrack, &nv)
	forward(*aport, atrack, &na)
	go func() {
		for range time.Tick(10 * time.Second) {
			log.Printf("packets/10s: video=%d audio=%d keyframes_requested=%d", nv.Swap(0), na.Swap(0), nk.Swap(0))
		}
	}()

	se := webrtc.SettingEngine{}
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetICEMulticastDNSMode(ice.MulticastDNSModeQueryOnly)
	if *ip != "" {
		se.SetNAT1To1IPs([]string{*ip}, webrtc.ICECandidateTypeHost)
	}
	me := &webrtc.MediaEngine{}
	if err := me.RegisterDefaultCodecs(); err != nil {
		log.Fatal(err)
	}
	ir := &interceptor.Registry{}
	// NACK for retransmission, SR and RR reports for audio and video sync, and congestion feedback
	if err := webrtc.RegisterDefaultInterceptors(me, ir); err != nil {
		log.Fatal(err)
	}
	api := webrtc.NewAPI(webrtc.WithSettingEngine(se), webrtc.WithMediaEngine(me), webrtc.WithInterceptorRegistry(ir))

	var mu sync.Mutex
	var cur *webrtc.PeerConnection

	http.HandleFunc(root+"{$}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html")
		w.Header().Set("Cache-Control", "no-store")
		io.WriteString(w, page)
	})
	http.HandleFunc(root+"log", func(w http.ResponseWriter, r *http.Request) { log.Println("tv:", r.URL.Query().Get("m")) })
	http.HandleFunc("POST "+root+"offer", func(w http.ResponseWriter, r *http.Request) {
		var offer webrtc.SessionDescription
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<10)).Decode(&offer); err != nil {
			http.Error(w, err.Error(), 400)
			return
		}
		pc, err := api.NewPeerConnection(webrtc.Configuration{})
		if err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		ok := false
		defer func() {
			if !ok {
				pc.Close()
			}
		}()
		for _, t := range []*webrtc.TrackLocalStaticRTP{vtrack, atrack} {
			sender, err := pc.AddTrack(t)
			if err != nil {
				http.Error(w, err.Error(), 500)
				return
			}
			isVideo := t == vtrack
			go func() { // pion needs the RTCP to be read; the video answers PLI and FIR
				for {
					pkts, _, err := sender.ReadRTCP()
					if err != nil {
						return
					}
					if !isVideo {
						continue
					}
					for _, p := range pkts {
						switch p.(type) {
						case *rtcp.PictureLossIndication:
							keyframe("PLI")
						case *rtcp.FullIntraRequest:
							keyframe("FIR")
						}
					}
				}
			}()
		}
		pc.OnICEConnectionStateChange(func(s webrtc.ICEConnectionState) {
			log.Println("ice:", s)
			if s == webrtc.ICEConnectionStateConnected { // sends the first keyframe now, without waiting for the PLI
				keyframe("connected")
			}
		})
		if err := pc.SetRemoteDescription(offer); err != nil {
			http.Error(w, err.Error(), 400)
			return
		}
		ans, err := pc.CreateAnswer(nil)
		if err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		done := webrtc.GatheringCompletePromise(pc)
		if err := pc.SetLocalDescription(ans); err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		<-done
		mu.Lock()
		if cur != nil {
			cur.Close()
		}
		cur, ok = pc, true
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(pc.LocalDescription())
	})
	log.Println("listening on :" + *port)
	log.Fatal(http.ListenAndServe(":"+*port, nil))
}
