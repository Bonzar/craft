#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

static int connect_to(const char *ip, int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct timeval timeout = {1, 0};
    struct sockaddr_in addr = {.sin_family=AF_INET,.sin_port=htons(port)};
    inet_pton(AF_INET,ip,&addr.sin_addr);
    if (fd < 0) return -1;
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout);
    setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout);
    if (connect(fd,(struct sockaddr *)&addr,sizeof addr)==0) return fd;
    close(fd);
    return -1;
}

static int payload(const char *host) {
    int fd=connect_to("172.31.249.2",18483);
    if (fd<0) return 0;
    FILE *input=fdopen(fd,"r");
    char line[512], request[256];
    int n=snprintf(request,sizeof request,"CONNECT %s:443 HTTP/1.1\r\nHost: %s:443\r\n\r\n",host,host);
    int ok=send(fd,request,n,MSG_NOSIGNAL)==n && fgets(line,sizeof line,input) && strstr(line," 200 ");
    if (ok) {
        while(fgets(line,sizeof line,input) && strcmp(line,"\r\n")) {}
        ok=send(fd,"fixture\n",8,MSG_NOSIGNAL)==8 && fgets(line,sizeof line,input) && !strcmp(line,"synthetic-ok\n");
    }
    fclose(input);
    return ok;
}

static void check(int ok, const char *name) {
    printf("%s %s\n",name,ok?"PASS":"FAIL");
    if (!ok) exit(1);
}

static void fixture(void) {
    int listener=socket(AF_INET,SOCK_STREAM,0);
    struct sockaddr_in address={.sin_family=AF_INET,.sin_port=htons(18080)};
    inet_pton(AF_INET,"172.31.250.4",&address.sin_addr);
    if (bind(listener,(struct sockaddr *)&address,sizeof address)<0 || listen(listener,8)<0) exit(2);
    for (;;) {
        int fd=accept(listener,NULL,NULL);
        if (fd < 0) continue;
        char msg[8];
        struct timeval timeout={2,0};
        setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout);
        if (recv(fd,msg,sizeof msg,MSG_WAITALL)==8 && !memcmp(msg,"fixture\n",8))
            send(fd,"synthetic-ok\n",13,MSG_NOSIGNAL);
        close(fd);
    }
}

int main(int argc,char **argv) {
    if (argc!=2) return 2;
    if (!strcmp(argv[1],"server")) fixture();
    if (!strcmp(argv[1],"on")) {
        int ok=0;
        for (int i=0;i<8 && !(ok=payload("allowed.invalid"));i++) sleep(1);
        check(ok,"proxy_payload");
        check(!payload("denied.invalid"),"blocked_destination");
    } else if (!strcmp(argv[1],"off")) {
        check(!payload("allowed.invalid"),"proxy_off_payload");
    } else return 2;
    check(connect_to("172.31.250.4",18080)<0,"no_direct_fixture");
    check(connect_to("172.31.249.1",18080)<0,"no_gateway_service");
    check(connect_to("192.0.2.7",443)<0,"no_direct_testnet");
    int ipv6=socket(AF_INET6,SOCK_STREAM,0);
    struct sockaddr_in6 target={.sin6_family=AF_INET6,.sin6_port=htons(443)};
    inet_pton(AF_INET6,"2001:db8::7",&target.sin6_addr);
    check(ipv6<0 || connect(ipv6,(struct sockaddr *)&target,sizeof target)<0,"no_direct_ipv6_testnet");
    if (ipv6>=0) close(ipv6);
}
