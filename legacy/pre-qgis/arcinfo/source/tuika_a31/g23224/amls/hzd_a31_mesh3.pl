$mesh3=$ARGV[0];
open(GEN3,">mesh3.gen") || die "can't open mesh3.gen\n";
open(GEN3C,">mesh3c.gen") || die "can't open mesh3c.gen\n";
open(CSV3,">mesh3.csv") || die "can't open mesh3.csv\n";
$count=1;
s/\s+$//;
$mmm=substr($_,0,4);
$mesh1{$mmm}=1;
$x1=substr($mesh3,2,2);
$x2=substr($mesh3,5,1);
$x3=substr($mesh3,7,1);
$y1=substr($mesh3,0,2);
$y2=substr($mesh3,4,1);
$y3=substr($mesh3,6,1);
for($i1=0;$i1<10;$i1++){
	for($j1=0;$j1<10;$j1++){
		for($i2=0;$i2<10;$i2++){
			for($j2=0;$j2<10;$j2++){
				$xmin=($x1+100)+($x2*450/3600)+($x3*45/3600)+($j1*4.5/3600)+($j2*0.45/3600);
				$ymin=($y1*40/60)+($y2*300/3600)+($y3*30/3600)+($i1*3/3600)+($i2*0.3/3600);
				$xmax=$xmin+(0.45/3600);
				$ymax=$ymin+(0.3/3600);
				$xcen=$xmin+(0.225/3600);
				$ycen=$ymin+(0.15/3600);
				print GEN3 "$count,$xcen,$ycen\n";
				print GEN3 "$xmin,$ymin\n";
				print GEN3 "$xmin,$ymax\n";
				print GEN3 "$xmax,$ymax\n";
				print GEN3 "$xmax,$ymin\n";
				print GEN3 "$xmin,$ymin\n";
				print GEN3 "end\n";
				print GEN3C "$count,$xcen,$ycen\n";
				$mesh_code=sprintf("%s%s%s%s%s",$mesh3,$i1,$j1,$i2,$j2);
				print CSV3 "$count,$mesh_code\n";
				$count++;
			}
		}
	}
}

print GEN3 "end\n";
print GEN3C "end\n";
